"""The held-out test of the recommender (X-BEN-04, F-REC-06), run once on documents nobody tuned on.

It reads two calibration documents measured on the same corpus, golden set and grid, one with the
committed rules (`r4`) and one with the rules before them (`r3`), and compares them with each other,
with the fixed default and with a cell drawn at random from the headline grid. The unit is the
manifest group. No file or network access here: only the arm scores are measured again, question by
question, through the sweep (`score_arms`).

Definitions, fixed before the set was opened (docs/build-log.md, `HOLDOUT`):

- the primary metric is MRR@10 per group, the primary quantity the paired difference `r4 - X`;
- regret is measured against one best per group, shared by every arm: the headline grid plus the
  exact `r4` and `r3` cells;
- an `r3` recommendation scored by the stub LLM counts as not measured (its group leaves `r4 - r3`
  and r3's means only); a stubbed `r4` stops the comparison;
- a group with a failed grid, default or recommended cell leaves every difference.
"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import ValidationError

from retrivex.bench import calibrate, report
from retrivex.bench.config import SweepError, SweepSpec
from retrivex.bench.golden import (
    MIN_EVIDENCE_CHARS,
    CorpusDoc,
    GoldenError,
    GoldenItem,
    NormalisedText,
    resolve_item,
)
from retrivex.bench.sweep import BUDGET_CHARS, BUDGET_MRR, EmbeddingCache, run_sweep
from retrivex.config import Settings
from retrivex.providers.llm.fake import FakeLLM
from retrivex.recommend import confidence
from retrivex.recommend.modifiers import RULES_REVISION

KIND = "heldout_comparison"
COMPARISON_JSON = "heldout_comparison.json"
RULES_COMMIT = "cda1835"  # tag review/R4: the rules under test
BASELINES = ("random", "default", "r3")
ARMS = ("r4", "r3", "default", "random")
MARGIN = report.CHANCE_MARGIN
MIN_GROUPS = 6  # fewer and the group bootstrap is not reliable: never "better" or "worse"
MIN_QUESTIONS = 5  # a group with fewer answerable questions is marked
MAX_EXCLUDED = 7
RESAMPLES = 10_000
SEED = 42
TOLERANCE = 1e-9

Scores = Mapping[str, Mapping[str, Mapping[str, float]]]  # group -> arm -> question -> RR

ARM_NAMES = {
    "r4": "Recommender (R4 rules)",
    "r3": "Previous rules (R3)",
    "default": "Fixed default: recursive 512/50, hybrid, no reranker",
    "random": "Random headline-grid cell (expected value)",
}
DIFFERENCE_NAMES = {"random": "random cell", "default": "fixed default", "r3": "previous rules"}


# -- questions that cannot be used ----------------------------------------------------------------


def split_items(
    records: Sequence[Mapping[str, Any]], docs: Sequence[CorpusDoc]
) -> tuple[list[GoldenItem], list[dict[str, str]], list[str]]:
    """(usable items, excluded `{id, reason}`, unknown keys dropped) of raw golden records.

    An excluded question is left out of every arm. No record is changed beyond dropping keys a
    golden item does not have. A record without an id, or an id used twice, raises `GoldenError`.
    """
    group_of = {d.name: d.group for d in docs}
    groups = set(group_of.values())
    texts = {d.name: d.text for d in docs}
    fields = set(GoldenItem.model_fields) - {"spans"}
    documents: dict[str, NormalisedText] = {}
    kept: list[GoldenItem] = []
    excluded: list[dict[str, str]] = []
    dropped: set[str] = set()
    seen: set[str] = set()
    for number, record in enumerate(records, start=1):
        item_id = record.get("id")
        if not isinstance(item_id, str) or not item_id:
            raise GoldenError(f"record {number}: no id")
        if item_id in seen:
            raise GoldenError(f"record {number}: duplicate id {item_id!r}")
        seen.add(item_id)
        dropped |= set(record) - fields
        data = {"source": "curated", **{k: v for k, v in record.items() if k in fields}}
        reason = None
        try:
            item = GoldenItem.model_validate(data)
        except ValidationError as exc:
            quotes = data.get("evidence")
            short = isinstance(quotes, list) and any(
                isinstance(q, str) and len(q.strip()) < MIN_EVIDENCE_CHARS for q in quotes
            )
            names = sorted({".".join(str(p) for p in e["loc"]) or "item" for e in exc.errors()})
            reason = (
                f"evidence quote under {MIN_EVIDENCE_CHARS} characters"
                if short
                else f"invalid item ({', '.join(names)})"
            )
        else:
            done, missing = resolve_item(item, texts, documents)
            if item.doc is not None and item.doc not in group_of:
                reason = "names a document that is not in the corpus"
            elif item.group not in groups:
                reason = "tagged with a group that is not in the corpus"
            elif item.doc is not None and group_of[item.doc] != item.group:
                reason = "tagged with another group than its document's"
            elif missing:
                reason = "evidence quote not found in its document"
            elif any(documents[done.doc or ""].repeats(q) for q in done.evidence):
                reason = "evidence quote found more than once in its document"
            else:
                kept.append(item)
        if reason:
            excluded.append({"id": item_id, "reason": reason})
    return kept, excluded, sorted(dropped)


# -- per-question scores --------------------------------------------------------------------------


def default_primaries(embedding_model: str) -> dict[str, Any]:
    """The fixed product default: recursive 512/50, hybrid, no reranker."""
    return confidence.primary_config(
        {"method": "recursive", "chunk_size": 512, "overlap": 50},
        {"strategy": "hybrid"},
        {"method": "none"},
        embedding_model,
    )


def is_stubbed(primaries: Mapping[str, Any]) -> bool:
    reranking = primaries["reranking"]
    return calibrate.uses_fake_llm(str(reranking["method"]), reranking.get("parameters", {}))


async def question_scores(
    primaries: Mapping[str, Any],
    docs: Sequence[CorpusDoc],
    items: Sequence[GoldenItem],
    cache: EmbeddingCache,
    *,
    spec: SweepSpec,
    settings: Settings | None = None,
) -> dict[str, float]:
    """`{question id: reciprocal rank}` of one configuration over `docs` (one group's documents):
    a one-cell sweep of exactly `primaries` within the grid `spec`, one question at a time."""
    names = [d.name for d in docs]
    one = calibrate.recommended_spec(primaries, spec).model_copy(
        update={"documents": names, "groups": None}
    )
    cfg = settings or calibrate.offline_settings(one.embedding_models[0])
    scores: dict[str, float] = {}
    for item in items:
        if not item.answerable or item.doc not in names:
            continue
        run = await run_sweep(one, docs, [item], settings=cfg, llm=FakeLLM(), cache=cache)
        cell = run.configs[0]
        if cell.status != "ok":
            raise SweepError(f"question {item.id!r} could not be scored: {cell.error}")
        scores[item.id] = cell.metrics[report.MRR_KEY]
    return scores


def headline_spec(spec: SweepSpec) -> SweepSpec:
    """The grid without the rerankers that only call the stub LLM."""
    kept = [r for r in spec.rerankers if not calibrate.uses_fake_llm(r.name, r.parameters)]
    return spec.model_copy(update={"rerankers": kept})


def _by_group(document: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {g["group"]: g for g in document["groups"]}


def _problems(
    group4: Mapping[str, Any], group3: Mapping[str, Any], kept_ids: set[str]
) -> tuple[str | None, str | None]:
    """(why the group leaves every difference, why r3 alone is not measured)."""
    reasons: list[str] = []
    r3_stubbed = is_stubbed(group3["recommendation"]["primaries"])
    if group4["recommended_cell"]["status"] != "ok":
        reasons.append(f"r4 cell failed: {group4['recommended_cell']['error']}")
    if not r3_stubbed and group3["recommended_cell"]["status"] != "ok":
        reasons.append(f"r3 cell failed: {group3['recommended_cell']['error']}")
    failed = sum(1 for c in group4["cells"] if c["id"] in kept_ids and c["status"] != "ok")
    if failed:
        reasons.append(f"{failed} of {len(kept_ids)} headline grid cells failed (default included)")
    r3_reason = "its recommendation is scored by the stub LLM" if r3_stubbed else None
    return "; ".join(reasons) or None, r3_reason


async def score_arms(
    r4_doc: Mapping[str, Any],
    r3_doc: Mapping[str, Any],
    docs: Sequence[CorpusDoc],
    items: Sequence[GoldenItem],
    *,
    cache: EmbeddingCache,
    settings: Settings | None = None,
) -> dict[str, dict[str, dict[str, float]]]:
    """Per-question reciprocal ranks of r4, r3 and the default for every measured group."""
    spec = SweepSpec.model_validate(r4_doc["spec"])
    kept_ids = {c.config_id for c in headline_spec(spec).configs()}
    old = _by_group(r3_doc)
    scores: dict[str, dict[str, dict[str, float]]] = {}
    for name, group in _by_group(r4_doc).items():
        if name not in old:
            raise SweepError(f"group '{name}' is only in one of the two results")
        excluded, r3_reason = _problems(group, old[name], kept_ids)
        if excluded:
            continue
        members = [d for d in docs if d.group == name]
        arms = {
            "r4": group["recommendation"]["primaries"],
            "default": default_primaries(spec.embedding_models[0]),
        }
        if r3_reason is None:
            arms["r3"] = old[name]["recommendation"]["primaries"]
        scores[name] = {
            arm: await question_scores(
                primaries, members, items, cache, spec=spec, settings=settings
            )
            for arm, primaries in arms.items()
        }
    return scores


# -- statistics -----------------------------------------------------------------------------------


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def _quantile(ordered: Sequence[float], q: float) -> float:
    """Linear interpolation between the closest ranks of sorted values, `q` in 0-1."""
    position = q * (len(ordered) - 1)
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _interval(means: list[float]) -> tuple[float, float]:
    means.sort()
    return _quantile(means, 0.025), _quantile(means, 0.975)


def bootstrap_groups(
    diffs: Sequence[float], n: int = RESAMPLES, seed: int = SEED
) -> tuple[float, float]:
    """95% interval of the mean difference over resamples of the groups."""
    rng = random.Random(seed)
    size = len(diffs)
    return _interval([_mean(rng.choices(diffs, k=size)) for _ in range(n)])


def bootstrap_questions(
    groups: Sequence[Sequence[float]], n: int = RESAMPLES, seed: int = SEED
) -> tuple[float, float]:
    """95% interval over resamples of the paired question differences within each group, the
    groups kept and weighted equally."""
    rng = random.Random(seed)
    return _interval([_mean([_mean(rng.choices(g, k=len(g))) for g in groups]) for _ in range(n)])


def verdict(diffs: Sequence[float], ci: tuple[float, float] | None) -> str:
    """`better`, `worse`, `same` or `not_distinguished`; with fewer than `MIN_GROUPS` groups the
    first two are `higher` and `lower`; `not_measured` without a group."""
    if not diffs or ci is None:
        return "not_measured"
    if all(abs(d) <= TOLERANCE for d in diffs):
        return "same"
    mean, few = _mean(diffs), len(diffs) < MIN_GROUPS
    if mean > MARGIN + TOLERANCE and ci[0] > TOLERANCE:
        return "higher" if few else "better"
    if mean < -MARGIN - TOLERANCE and ci[1] < -TOLERANCE:
        return "lower" if few else "worse"
    return "not_distinguished"


# -- the comparison -------------------------------------------------------------------------------


def _same_metrics(a: Mapping[str, float], b: Mapping[str, float]) -> bool:
    return set(a) == set(b) and all(abs(a[k] - b[k]) <= TOLERANCE for k in a)


def _check_pair(r4_doc: Mapping[str, Any], r3_doc: Mapping[str, Any]) -> SweepSpec:
    """Refuse two results that did not measure the same grid on the same inputs."""
    if r4_doc["rules_revision"] != RULES_REVISION or r3_doc["rules_revision"] >= RULES_REVISION:
        raise SweepError(
            f"expected rules revision {RULES_REVISION} and an earlier one, got "
            f"{r4_doc['rules_revision']} and {r3_doc['rules_revision']}"
        )
    for key in ("corpus_sha256", "golden_sha256", "measurement_revision"):
        if r4_doc["environment"].get(key) != r3_doc["environment"].get(key):
            raise SweepError(f"the two results differ in {key}")
    if r4_doc["spec"] != r3_doc["spec"]:
        raise SweepError("the two results used different grids")
    new, old = _by_group(r4_doc), _by_group(r3_doc)
    if set(new) != set(old):
        raise SweepError("the two results hold different groups")
    for name, group in new.items():
        other = old[name]
        if (
            group["documents"] != other["documents"]
            or group["golden_counts"] != other["golden_counts"]
        ):
            raise SweepError(f"group '{name}': different documents or questions")
        cells = {c["id"]: c for c in group["cells"]}
        theirs = {c["id"]: c for c in other["cells"]}
        if set(cells) != set(theirs):
            raise SweepError(f"group '{name}': different grid cells")
        for cell_id, cell in cells.items():
            twin = theirs[cell_id]
            if cell["status"] != twin["status"] or not _same_metrics(
                cell["metrics"], twin["metrics"]
            ):
                raise SweepError(f"group '{name}': cell {cell_id} has different metrics")
    return SweepSpec.model_validate(r4_doc["spec"])


def _whole_corpus(group: Mapping[str, Any], spec: SweepSpec) -> float | None:
    """MRR@10 of the nearest grid cell on the whole-corpus index; None when not a real figure."""
    result = group["whole_corpus_result"]
    match = calibrate.map_to_grid(group["recommendation"]["primaries"], spec)
    stubbed = calibrate.uses_fake_llm(match.cell.reranker.name, match.cell.reranker.parameters)
    return None if result is None or stubbed else result["mrr"]


def _group_record(
    group4: Mapping[str, Any],
    group3: Mapping[str, Any],
    spec: SweepSpec,
    default_id: str,
    scores: Mapping[str, Mapping[str, float]] | None,
) -> dict[str, Any]:
    name = group4["group"]
    kept_ids = {c.config_id for c in headline_spec(spec).configs()}
    grid = {c["id"]: c for c in group4["cells"] if c["id"] in kept_ids}
    if set(grid) != kept_ids:
        raise SweepError(f"group '{name}': the headline grid is not complete")
    excluded, r3_reason = _problems(group4, group3, kept_ids)
    exact = {"r4": group4["recommended_cell"]}
    if r3_reason is None:
        exact["r3"] = group3["recommended_cell"]
    answerable = group4["golden_counts"]["answerable"]
    record: dict[str, Any] = {
        "group": name,
        "questions": answerable,
        "documents": len(group4["documents"]),
        "few_questions": answerable < MIN_QUESTIONS,
        "status": "not_measured" if excluded else "measured",
        "reason": excluded,
        "r3_reason": r3_reason,
        "r4_is_default": group4["recommended_cell"]["id"] == default_id,
        "recommendations": {
            "r4": report._recommended(group4["recommendation"]["primaries"]),
            "r3": report._recommended(group3["recommendation"]["primaries"]),
        },
        "whole_corpus": {
            "r4": _whole_corpus(group4, spec),
            "r3": None if r3_reason else _whole_corpus(group3, spec),
        },
        "best": None,
        "arms": {},
    }
    if excluded:
        return record

    shared = dict(grid)
    for arm, cell in exact.items():
        twin = shared.setdefault(cell["id"], cell)
        if not _same_metrics(twin["metrics"], cell["metrics"]):
            raise SweepError(f"group '{name}': the {arm} cell differs from the same grid cell")
    values = [c["metrics"][report.MRR_KEY] for c in shared.values()]
    best = max(values)
    best_budget = max(c["metrics"][BUDGET_MRR] for c in shared.values())
    record["best"] = {"mrr": best, "mrr_budget": best_budget}

    def rank(mrr: float) -> int:
        return 1 + sum(1 for v in values if v > mrr + TOLERANCE)

    cells = {**exact, "default": grid[default_id]}
    for arm, cell in cells.items():
        mrr, budget = cell["metrics"][report.MRR_KEY], cell["metrics"][BUDGET_MRR]
        measured = None if scores is None else scores.get(arm)
        if measured is None or len(measured) != answerable:
            raise SweepError(f"group '{name}': {arm} needs a score for each answerable question")
        if abs(_mean(list(measured.values())) - mrr) > TOLERANCE:
            raise SweepError(f"group '{name}': the {arm} question mean is not its cell's MRR@10")
        record["arms"][arm] = {
            "mrr": mrr,
            "mrr_budget": budget,
            "regret": best - mrr,
            "regret_budget": best_budget - budget,
            "top1": float(rank(mrr) <= 1),
            "top3": float(rank(mrr) <= 3),
        }
    ids = set(scores["r4"]) if scores else set()
    if scores and any(set(scores[arm]) != ids for arm in cells):
        raise SweepError(f"group '{name}': the arms scored different questions")

    drawn = [grid[i]["metrics"] for i in sorted(grid)]
    mrr = _mean([m[report.MRR_KEY] for m in drawn])
    budget = _mean([m[BUDGET_MRR] for m in drawn])
    record["arms"]["random"] = {
        "mrr": mrr,
        "mrr_budget": budget,
        "regret": best - mrr,
        "regret_budget": best_budget - budget,
        "top1": _mean([float(rank(m[report.MRR_KEY]) <= 1) for m in drawn]),
        "top3": _mean([float(rank(m[report.MRR_KEY]) <= 3) for m in drawn]),
    }
    return record


def _arm_summary(groups: Sequence[Mapping[str, Any]], arm: str) -> dict[str, Any]:
    rows = [g["arms"][arm] for g in groups if arm in g["arms"]]
    if not rows:
        return {"groups": 0}
    return {
        "groups": len(rows),
        "mean_mrr": _mean([r["mrr"] for r in rows]),
        "mean_mrr_budget": _mean([r["mrr_budget"] for r in rows]),
        "mean_regret": _mean([r["regret"] for r in rows]),
        "mean_regret_budget": _mean([r["regret_budget"] for r in rows]),
        "top1": sum(r["top1"] for r in rows),
        "top3": sum(r["top3"] for r in rows),
    }


def _paired(diffs: Sequence[float]) -> dict[str, Any]:
    """Mean, group interval and groups won, tied and lost."""
    return {
        "mean": _mean(diffs) if diffs else None,
        "interval_groups": list(bootstrap_groups(diffs)) if diffs else None,
        "won": sum(1 for d in diffs if d > TOLERANCE),
        "tied": sum(1 for d in diffs if abs(d) <= TOLERANCE),
        "lost": sum(1 for d in diffs if d < -TOLERANCE),
    }


def _difference(groups: Sequence[Mapping[str, Any]], scores: Scores, other: str) -> dict[str, Any]:
    used = [g for g in groups if "r4" in g["arms"] and other in g["arms"]]
    diffs = [g["arms"]["r4"]["mrr"] - g["arms"][other]["mrr"] for g in used]
    budget = [g["arms"]["r4"]["mrr_budget"] - g["arms"][other]["mrr_budget"] for g in used]
    out = {"groups": [g["group"] for g in used], "n": len(used), **_paired(diffs)}
    questions = None
    if used and other != "random":  # a random cell has no questions of its own
        questions = list(
            bootstrap_questions(
                [
                    [
                        scores[g["group"]]["r4"][q] - scores[g["group"]][other][q]
                        for q in sorted(scores[g["group"]]["r4"])
                    ]
                    for g in used
                ]
            )
        )
    ci = out["interval_groups"]
    out["interval_questions"] = questions
    out["too_few_groups"] = len(used) < MIN_GROUPS
    out["verdict"] = verdict(diffs, None if ci is None else (ci[0], ci[1]))
    out["budget"] = _paired(budget)
    return out


def compare(
    r4_doc: Mapping[str, Any],
    r3_doc: Mapping[str, Any],
    scores: Scores,
    *,
    exclusions: Sequence[Mapping[str, str]] = (),
    set_fingerprint: str = "",
) -> dict[str, Any]:
    """The `heldout_comparison.json` document."""
    spec = _check_pair(r4_doc, r3_doc)
    model = spec.embedding_models[0]
    default_id = calibrate._default_cell(headline_spec(spec), calibrate.offline_settings(model))
    if default_id is None:
        raise SweepError("the grid has no cell of the fixed default")
    old = _by_group(r3_doc)
    records: list[dict[str, Any]] = []
    for name, group in _by_group(r4_doc).items():
        if is_stubbed(group["recommendation"]["primaries"]):
            raise SweepError(f"group '{name}': the r4 recommendation is scored by the stub LLM")
        records.append(_group_record(group, old[name], spec, default_id, scores.get(name)))

    environment = r4_doc["environment"]
    return {
        "schema_version": 1,
        "kind": KIND,
        "metric": report.MRR_KEY,
        "embedding_model": model,
        "rules_commit": RULES_COMMIT,
        "rules_revision": {"r4": r4_doc["rules_revision"], "r3": r3_doc["rules_revision"]},
        "commits": {"r4": environment["git_sha"], "r3": r3_doc["environment"]["git_sha"]},
        "corpus_sha256": environment.get("corpus_sha256"),
        "golden_sha256": environment.get("golden_sha256"),
        "set_fingerprint": set_fingerprint,
        "group_count": len(records),
        "groups_recommending_default": sum(1 for r in records if r["r4_is_default"]),
        "headline_cells": len(list(headline_spec(spec).configs())),
        "arms": {arm: _arm_summary(records, arm) for arm in ARMS},
        "differences": {other: _difference(records, scores, other) for other in BASELINES},
        "exclusions": [dict(e) for e in exclusions],
        "groups": records,
    }


# -- the report -----------------------------------------------------------------------------------

# `{d}` is the mean difference, `{a}` and `{b}` the group interval, `{n}` the groups compared.
SENTENCES: dict[str, dict[str, str]] = {
    "random": {
        "better": "On documents it was not tuned on, the recommender beats a randomly chosen "
        "configuration ({d} MRR@10, 95% interval {a} to {b}).",
        "not_distinguished": "The recommender is not shown to beat a randomly chosen "
        "configuration ({d}, {a} to {b}{few}).",
        "worse": "The recommender does worse than a randomly chosen configuration ({d}, {a} to "
        "{b}). It should not be relied on to choose a configuration.",
        "higher": "On documents it was not tuned on, the recommender's mean MRR@10 is higher in "
        "these {n} groups than that of a randomly chosen configuration ({d}, 95% interval {a} to "
        "{b}{few}).",
        "lower": "The recommender's mean MRR@10 is lower in these {n} groups than that of a "
        "randomly chosen configuration ({d}, {a} to {b}{few}). It should not be relied on to "
        "choose a configuration.",
        "same": "The recommender scores the same as a randomly chosen configuration in every "
        "group.",
        "not_measured": "No group could be measured against a randomly chosen configuration.",
    },
    "default": {
        "better": "It also beats always using the default ({d}, {a} to {b}).",
        "same": "It gives the same results as always using the default: its advice adds nothing "
        "measurable here.",
        "not_distinguished": "It is not shown to beat always using the default ({d}, {a} to "
        "{b}{few}); using the default is as good a choice on this evidence.",
        "worse": "Always using the default would have been better ({d}, {a} to {b}). The "
        "exceptions the rules make to it cost quality here.",
        "higher": "Its mean MRR@10 is higher in these {n} groups than when the default is always "
        "used ({d}, {a} to {b}{few}).",
        "lower": "Its mean MRR@10 is lower in these {n} groups than when the default is always "
        "used ({d}, {a} to {b}{few}). The exceptions the rules make to it cost quality here.",
        "not_measured": "No group could be measured against the default.",
    },
    "r3": {
        "better": "The R4 change helped: {d} over the previous rules ({a} to {b}), as the "
        "in-sample analysis predicted.",
        "not_distinguished": "The R4 change is not shown to help on new data ({d}, {a} to "
        "{b}{few}), although it did in-sample.",
        "worse": "The R4 change made results worse on new data ({d}, {a} to {b}). The in-sample "
        "gain did not carry over.",
        "higher": "With the R4 change, mean MRR@10 is higher in these {n} groups than with the "
        "previous rules ({d}, {a} to {b}{few}).",
        "lower": "With the R4 change, mean MRR@10 is lower in these {n} groups than with the "
        "previous rules ({d}, {a} to {b}{few}). The in-sample gain did not carry over.",
        "same": "The R4 change makes no difference on new data: both sets of rules score the same "
        "in every group.",
        "not_measured": "The previous rules could not be measured on any group, so the R4 change "
        "is not tested here.",
    },
}
FIRST = (
    "The rules were fixed at commit {commit} before this set was opened. In {k} of {n} groups they "
    "recommend the fixed default itself, so there this test cannot separate the two."
)
LIMITATIONS = (
    "Documents and questions were written by an AI agent, not by users, and the author had seen "
    "the repository's default settings (512/50, hybrid) in CLAUDE.md/AGENTS.md, which could favour "
    "the default and therefore R4; {n} groups from one author; short documents; one small "
    "embedder; in-memory search, not Postgres; no language model or cross-encoder; augmentations "
    'not measured; only the 48-cell grid defines "best" and "random".'
)
LAST = (
    "No rule was changed because of this result. The set has now been used, and is no longer held "
    "out."
)


def _f(value: float | None) -> str:
    return "—" if value is None else f"{value:.3f}"


def _signed(value: float | None) -> str:
    return "—" if value is None else f"{value:+.3f}"


def _range(interval: Sequence[float] | None) -> str:
    return "—" if interval is None else f"{_signed(interval[0])} to {_signed(interval[1])}"


def _count(value: float) -> str:
    return str(int(value)) if value == int(value) else f"{value:.2f}"


def sentence(other: str, difference: Mapping[str, Any]) -> str:
    """The result sentence against `other`, chosen by the verdict."""
    ci = difference["interval_groups"] or (None, None)
    few = "; too few groups for a reliable interval" if difference["too_few_groups"] else ""
    return SENTENCES[other][difference["verdict"]].format(
        d=_signed(difference["mean"]),
        a=_signed(ci[0]),
        b=_signed(ci[1]),
        n=difference["n"],
        few=few,
    )


def _arm_rows(c: Mapping[str, Any]) -> list[str]:
    rows = [
        "| arm | groups | mean MRR@10 | mean regret | top-1 | top-3 |",
        "|---|---|---|---|---|---|",
    ]
    for arm in ARMS:
        s = c["arms"][arm]
        if not s["groups"]:
            rows.append(f"| {ARM_NAMES[arm]} | 0 | — | — | — | — |")
            continue
        rows.append(
            f"| {ARM_NAMES[arm]} | {s['groups']} | {_f(s['mean_mrr'])} | {_f(s['mean_regret'])} | "
            f"{_count(s['top1'])} | {_count(s['top3'])} |"
        )
    return rows


def _difference_rows(c: Mapping[str, Any]) -> list[str]:
    rows = [
        "| R4 rules minus | groups | mean difference | 95% interval, resampling groups | "
        "95% interval, resampling questions | won / tied / lost | verdict |",
        "|---|---|---|---|---|---|---|",
    ]
    for other in BASELINES:
        d = c["differences"][other]
        few = " (too few groups for a reliable interval)" if d["too_few_groups"] else ""
        rows.append(
            f"| {DIFFERENCE_NAMES[other]} | {d['n']} | {_signed(d['mean'])} | "
            f"{_range(d['interval_groups'])}{few} | {_range(d['interval_questions'])} | "
            f"{d['won']} / {d['tied']} / {d['lost']} | {d['verdict'].replace('_', ' ')} |"
        )
    rows += [
        "",
        f"The same by MRR within {BUDGET_CHARS:,} retrieved characters (secondary, no verdict):",
        "",
        "| R4 rules minus | mean difference | 95% interval, resampling groups | "
        "won / tied / lost |",
        "|---|---|---|---|",
    ]
    for other in BASELINES:
        b = c["differences"][other]["budget"]
        mean, interval = _signed(b["mean"]), _range(b["interval_groups"])
        rows.append(
            f"| {DIFFERENCE_NAMES[other]} | {mean} | {interval} | "
            f"{b['won']} / {b['tied']} / {b['lost']} |"
        )
    return rows


def _group_rows(c: Mapping[str, Any]) -> list[str]:
    rows = [
        "| group | questions | R4 recommends | R3 recommends | R4 | R3 | default | random | best |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for g in c["groups"]:
        arms = g["arms"]
        scores = [_f(arms[a]["mrr"]) if a in arms else "not measured" for a in ARMS]
        rows.append(
            f"| {g['group']} | {g['questions']}{' *' if g['few_questions'] else ''} | "
            f"{g['recommendations']['r4']} | {g['recommendations']['r3']} | "
            f"{' | '.join(scores)} | {_f(g['best']['mrr']) if g['best'] else '—'} |"
        )
    if any(g["few_questions"] for g in c["groups"]):
        rows += ["", f"\\* fewer than {MIN_QUESTIONS} answerable questions."]
    notes = [
        f"- **{g['group']}**: not measured, left out of every difference: {g['reason']}."
        for g in c["groups"]
        if g["reason"]
    ]
    notes += [
        f"- **{g['group']}**: R3 not measured, {g['r3_reason']}; the group is left out of "
        "`R4 minus previous rules` and of R3's means only."
        for g in c["groups"]
        if g["r3_reason"]
    ]
    return [*rows, *(["", *notes] if notes else [])]


def render(comparison: Mapping[str, Any]) -> str:
    """`docs/heldout-report.md`, built only from the comparison. The sentences follow from the
    verdicts; nobody picks them."""
    c = comparison
    n, differences = c["group_count"], c["differences"]
    r3, r4 = c["arms"]["r3"]["groups"], c["arms"]["r4"]["groups"]
    lines = [
        "# Held-out test of the recommender",
        "",
        "Generated from `bench/results/heldout_comparison.json` by `retrivex bench "
        "heldout-report`. Do not edit by hand.",
        "",
        FIRST.format(commit=c["rules_commit"], k=c["groups_recommending_default"], n=n),
        "",
    ]
    for other in BASELINES:
        lines += [sentence(other, differences[other]), ""]
    lines += ["## Arms", "", *_arm_rows(c), ""]
    if r3 < r4:
        lines += [f"R3's means cover {r3} groups, the other arms {r4}.", ""]
    lines += [
        "Regret is against one best per group for every arm: the "
        f"{c['headline_cells']} headline grid cells plus the exact R4 and R3 cells. The headline "
        "figures in the two `results.json` files take the best over the grid and one "
        "recommendation, so they can differ slightly.",
        "",
        "## Differences",
        "",
        *_difference_rows(c),
        "",
        "## By group",
        "",
        f"MRR@10 per group, embeddings `{c['embedding_model']}`.",
        "",
        *_group_rows(c),
        "",
        "Whole-corpus index, the grid cell nearest to each recommendation (listed, not "
        "interpreted):",
        "",
        "| group | R4 | R3 |",
        "|---|---|---|",
        *(
            f"| {g['group']} | {_f(g['whole_corpus']['r4'])} | {_f(g['whole_corpus']['r3'])} |"
            for g in c["groups"]
        ),
        "",
        "## Exclusions",
        "",
    ]
    if c["exclusions"]:
        lines += [
            f"{len(c['exclusions'])} question(s) left out of every arm:",
            "",
            *(f"- `{e['id']}`: {e['reason']}" for e in c["exclusions"]),
        ]
    else:
        lines.append("No question was left out.")
    lines += [
        "",
        "## Limitations",
        "",
        LIMITATIONS.format(n=n),
        "",
        "## Commits and fingerprint",
        "",
        f"- Rules under test: commit {c['rules_commit']} (tag `review/R4`), rules revision "
        f"{c['rules_revision']['r4']}. Previous rules: tag `review/R3`, rules revision "
        f"{c['rules_revision']['r3']}.",
        f"- Measured with commit {c['commits']['r4']} (R4) and {c['commits']['r3']} (R3).",
        f"- Set fingerprint (SHA-256): `{c['set_fingerprint']}`.",
        f"- Corpus SHA-256 `{c['corpus_sha256']}`, questions SHA-256 `{c['golden_sha256']}`.",
        "",
        LAST,
        "",
    ]
    return "\n".join(lines)
