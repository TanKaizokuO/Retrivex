"""LLM corpus profiler (F-ANL-06).

A stratified sample of the documents (per document type, capped characters) goes to the model; the
reply is validated against `ContentProfile`, enum values outside their list are replaced and
recorded, and when the model fails twice (or is not configured) a heuristic profile is built from
the content signals. `source` says which happened. Document text is never logged.
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from retrivex.providers.llm.base import LLM, LLMTask, complete_json
from retrivex.recommend.prompts import build_profile_messages

logger = logging.getLogger(__name__)

SAMPLE_SLOTS = 20
SAMPLE_CHARS = 1500
TOTAL_SAMPLE_CHARS = 30_000
MAX_LIST_ITEMS = 20
MAX_TEXT_CHARS = 1000
MAX_SAMPLE_QUERIES = 5
PROFILE_TEMPERATURE = 0.3
PROFILE_MAX_TOKENS = 2000

# field -> (allowed values, default)
ENUMS: dict[str, tuple[tuple[str, ...], str]] = {
    "structure_level": (("flat", "sectioned", "hierarchical", "mixed"), "flat"),
    "entity_density": (("low", "medium", "high"), "low"),
    "relationship_type": (
        ("independent", "sequential", "interconnected", "hierarchical_concepts"),
        "independent",
    ),
    "language_complexity": (("simple", "moderate", "dense", "technical"), "simple"),
}


class ContentProfile(BaseModel):
    """What the model says about a corpus. Missing keys take the defaults."""

    model_config = ConfigDict(extra="ignore")

    content_types: list[str] = []
    domain: str = "general"
    structure_level: str = "flat"
    entity_density: str = "low"
    relationship_type: str = "independent"
    expected_query_types: list[str] = []
    language_complexity: str = "simple"
    has_formulas: bool = False
    has_code: bool = False
    has_tables: bool = False
    has_images_referenced: bool = False
    has_cross_references: bool = False
    key_observations: list[str] = []
    reasoning: str = ""
    sample_queries: list[str] = []

    @model_validator(mode="before")
    @classmethod
    def _some_known_key(cls, data: Any) -> Any:
        if isinstance(data, dict) and not set(data) & set(cls.model_fields):
            raise ValueError("the object has none of the profile keys")
        return data

    @field_validator("content_types", "expected_query_types", "key_observations")
    @classmethod
    def _cap_list(cls, value: list[str]) -> list[str]:
        return [v[:MAX_TEXT_CHARS] for v in value[:MAX_LIST_ITEMS]]

    @field_validator("sample_queries")
    @classmethod
    def _cap_queries(cls, value: list[str]) -> list[str]:
        return [v[:MAX_TEXT_CHARS] for v in value[:MAX_SAMPLE_QUERIES] if v.strip()]

    @field_validator("domain", "reasoning")
    @classmethod
    def _cap_text(cls, value: str) -> str:
        return value[:MAX_TEXT_CHARS]


@dataclass(frozen=True)
class SampleDoc:
    name: str
    text: str
    doc_type: str


@dataclass(frozen=True)
class ProfileResult:
    profile: dict[str, Any]
    source: Literal["llm", "fallback"]
    error: str | None
    provider: str | None
    model: str | None
    replacements: list[dict[str, str]]
    samples: int
    samples_dropped: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "source": self.source,
            "error": self.error,
            "provider": self.provider,
            "model": self.model,
            "replacements": self.replacements,
            "samples": self.samples,
            "samples_dropped": self.samples_dropped,
        }


def public_error(error: str | None) -> str | None:
    """A provider failure reduced to its reason code; our own parse messages stay as they are."""
    if error is None or error.startswith(("reply was not", "schema validation")):
        return error
    return error.split(":", 1)[0]


def _spread(items: list[SampleDoc], count: int) -> list[SampleDoc]:
    """`count` items evenly spaced over `items` (sorted by length), ends included."""
    if len(items) <= count:
        return items
    if count == 1:
        return [items[-1]]
    return [items[round(i * (len(items) - 1) / (count - 1))] for i in range(count)]


def stratified_sample(docs: Sequence[SampleDoc]) -> tuple[list[tuple[str, str]], int]:
    """(`(doc_type, text)` samples, number dropped for the total budget).

    One bucket per document type, `max(1, 20 // buckets)` samples each, spread over the lengths;
    a sample is at most 1500 characters and all of them at most 30000.
    """
    buckets: dict[str, list[SampleDoc]] = {}
    for doc in docs:
        if doc.text.strip():
            buckets.setdefault(doc.doc_type, []).append(doc)
    per_bucket = max(1, SAMPLE_SLOTS // max(len(buckets), 1))
    chosen: list[SampleDoc] = []
    for doc_type in sorted(buckets):
        ordered = sorted(buckets[doc_type], key=lambda d: (len(d.text), d.name))
        chosen.extend(_spread(ordered, per_bucket))
    samples: list[tuple[str, str]] = []
    used = 0
    for doc in chosen:
        room = TOTAL_SAMPLE_CHARS - used
        if room <= 0:
            break
        text = doc.text[: min(SAMPLE_CHARS, room)]
        samples.append((doc.doc_type, text))
        used += len(text)
    return samples, len(chosen) - len(samples)


def heuristic_profile(
    docs: Sequence[SampleDoc], signals: Mapping[str, float], doc_type: str | None
) -> ContentProfile:
    """The profile without a model, from the content signals."""
    if not docs:
        return ContentProfile.model_construct()  # defaults; the validator is for replies

    def sig(key: str) -> float:
        return float(signals.get(key, 0) or 0)

    sentence = sig("avg_sentence_length")
    if doc_type in ("code", "technical"):
        complexity = "technical"
    elif sentence > 25:
        complexity = "dense"
    else:
        complexity = "simple" if sentence < 15 else "moderate"
    if sig("heading_depth") >= 3:
        structure = "hierarchical"
    else:
        structure = "sectioned" if sig("heading_density") > 0 else "flat"
    entities = sig("named_entity_density")
    return ContentProfile(
        content_types=sorted({d.doc_type for d in docs}),
        domain=doc_type or "general",
        structure_level=structure,
        entity_density="high" if entities >= 0.1 else "medium" if entities >= 0.04 else "low",
        language_complexity=complexity,
        has_formulas=sig("formula_ratio") > 0,
        has_code=sig("code_ratio") > 0.05,
        has_tables=sig("table_ratio") > 0,
        has_cross_references=sig("cross_ref_ratio") > 0,
        reasoning="Derived from the content signals; no language model profile is available.",
    )


def _replace_bad_enums(profile: ContentProfile) -> tuple[dict[str, Any], list[dict[str, str]]]:
    data = profile.model_dump()
    replacements: list[dict[str, str]] = []
    for name, (allowed, default) in ENUMS.items():
        value = str(data[name]).strip().lower()
        if value not in allowed:
            replacements.append({"field": name, "value": value[:50], "replaced_with": default})
            value = default
        data[name] = value
    return data, replacements


async def profile_corpus(
    llm: LLM | None,
    docs: Sequence[SampleDoc],
    *,
    signals: Mapping[str, float],
    doc_type: str | None,
    file_count: int,
    model: str | None = None,
    llm_error: str | None = None,
) -> ProfileResult:
    """Profile `docs`. `llm` is None when no model can be built (`llm_error` says why)."""
    samples, dropped = stratified_sample(docs)
    fallback = heuristic_profile(docs, signals, doc_type)

    def heuristic(error: str, *, provider: str | None) -> ProfileResult:
        return ProfileResult(
            fallback.model_dump(), "fallback", error, provider, None, [], len(samples), dropped
        )

    if not samples:
        return heuristic("no_documents", provider=None)
    if llm is None:
        return heuristic(llm_error or "not_configured", provider=None)
    total_words = int(signals.get("total_words", 0) or 0)
    completion = await complete_json(
        llm,
        ContentProfile,
        build_profile_messages(samples, file_count=file_count, total_words=total_words),
        fallback=fallback,
        task=LLMTask.PROFILE_CORPUS,
        model=model,
        temperature=PROFILE_TEMPERATURE,
        max_tokens=PROFILE_MAX_TOKENS,
    )
    if completion.source == "fallback":
        error = public_error(completion.error) or "failed"
        logger.warning("llm corpus profile failed", extra={"error": error, "samples": len(samples)})
        return heuristic(error, provider=llm.provider)
    profile, replacements = _replace_bad_enums(completion.value)
    used = completion.results[-1].model
    return ProfileResult(
        profile, "llm", None, llm.provider, used, replacements, len(samples), dropped
    )
