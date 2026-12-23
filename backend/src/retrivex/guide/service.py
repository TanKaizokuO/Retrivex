"""Strategy guide: the catalogue, search, pairs, comparison and decision trees (F-GDE-01 .. 04).

The data files next to this module are validated on load. `catalogue.json` holds the 39 catalogue
entries (8 chunking, 18 retrieval, 13 reranking) plus `supplementary` entries for the vocabulary
ids outside them (`sentence`, `semantic`, `graph_rag`, ...), so that every technique a pipeline can
name has a guide page (F-UI-26). Only the 39 are listed, searched and counted. Entry ids are
vocabulary ids; whether an entry can run here comes from the vocabulary, not from the files.

Three ids exist in two categories (`semantic`, `sentence_window`, `contextual`). Without a
category a bare id is the chunking entry; the other ones are `dense`, `sentence_window_retrieval`
and `contextual_rerank`, or the same id with `category`.

Pure: no FastAPI or database imports.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from retrivex.recommend.vocabulary import Vocabulary

Category = Literal["chunking", "retrieval", "reranking"]
CATEGORIES: tuple[Category, ...] = get_args(Category)
Complexity = Literal["simple", "moderate", "advanced"]
Latency = Literal["fast", "moderate", "slow"]
Cost = Literal["free", "low", "moderate", "high"]
Accuracy = Literal["baseline", "good", "excellent", "state-of-art"]

MIN_COMPARE, MAX_COMPARE = 2, 3


class Strategy(BaseModel):
    """One entry as stored in `catalogue.json`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    name: str
    category: Category
    aliases: list[str] = []
    summary: str
    guidance: str
    complexity: Complexity
    latency: Latency
    cost: Cost
    accuracy_tier: Accuracy
    requires_llm: bool
    requires_gpu: bool
    use_when: list[str] = Field(min_length=1)
    avoid_when: list[str] = Field(min_length=1)
    best_for: list[str] = Field(min_length=1)
    tradeoffs: str
    pairs_with: list[str]
    pro_tip: str
    example_config: dict[str, Any]  # model names in it are examples
    decision_factors: list[str] = Field(min_length=1)

    def search_text(self) -> str:
        lists = (*self.use_when, *self.avoid_when, *self.best_for, *self.decision_factors)
        return "\n".join((self.name, self.summary, self.guidance, *lists)).casefold()


class StrategyOut(Strategy):
    """An entry with its place in the guide and whether it can run in this environment."""

    in_catalogue: bool  # False for the supplementary entries
    available: bool
    unavailable_reason: str | None


class Catalogue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    entries: list[Strategy]
    supplementary: list[Strategy]

    def all(self) -> list[Strategy]:
        return [*self.entries, *self.supplementary]

    def find(self, ref: str, categories: Sequence[str]) -> Strategy | None:
        """By id or catalogue alias, trying the categories in order."""
        for category in categories:
            for entry in self.all():
                if entry.category == category and (ref == entry.id or ref in entry.aliases):
                    return entry
        return None

    @model_validator(mode="after")
    def _ids_and_pairs(self) -> Self:
        keys = [(e.category, name) for e in self.all() for name in (e.id, *e.aliases)]
        if len(keys) != len(set(keys)):
            raise ValueError("an id or alias is used twice in one category")
        for entry in self.all():
            unknown = [p for p in entry.pairs_with if self.find(p, CATEGORIES) is None]
            if unknown:
                raise ValueError(f"{entry.id} pairs with unknown ids {unknown}")
        return self


class Leaf(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    leaf: str
    reason: str


class Option(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    answer: str
    next: "Question | Leaf"


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    question: str
    options: list[Option] = Field(min_length=2)


@dataclass(frozen=True)
class GuideData:
    catalogue: Catalogue
    trees: dict[Category, Question]


def leaves(node: Question | Leaf) -> list[Leaf]:
    if isinstance(node, Leaf):
        return [node]
    return [leaf for option in node.options for leaf in leaves(option.next)]


@lru_cache
def load() -> GuideData:
    """The validated data files. Raises on a bad entry, pair or leaf."""
    folder = Path(__file__).parent
    catalogue = Catalogue.model_validate_json(
        (folder / "catalogue.json").read_text(encoding="utf-8")
    )
    raw = json.loads((folder / "decision_trees.json").read_text(encoding="utf-8"))
    if set(raw) != set(CATEGORIES):
        raise ValueError("decision_trees.json needs exactly one tree per category")
    trees = {category: Question.model_validate(raw[category]) for category in CATEGORIES}
    for category, tree in trees.items():
        for leaf in leaves(tree):
            if catalogue.find(leaf.leaf, (category,)) is None:
                raise ValueError(f"{category} tree leaf '{leaf.leaf}' has no guide entry")
    return GuideData(catalogue, trees)


class Guide:
    """The guide as seen from one environment (the vocabulary decides availability)."""

    def __init__(self, vocab: Vocabulary, data: GuideData | None = None) -> None:
        self.vocab = vocab
        self.data = data or load()

    def _out(self, entry: Strategy) -> StrategyOut:
        technique = self.vocab.get(entry.category, entry.id)
        return StrategyOut(
            **entry.model_dump(),
            in_catalogue=entry in self.data.catalogue.entries,
            available=technique is not None and technique.available,
            unavailable_reason=technique.reason
            if technique is not None
            else "not a technique of this build",
        )

    def get(self, ref: str, category: str | None = None) -> StrategyOut | None:
        """By id, catalogue alias or vocabulary alias (`vector`, `cross-encoder`, ...)."""
        key = ref.strip().lower()
        categories = [c for c in CATEGORIES if category is None or c == category]
        entry = self.data.catalogue.find(key, categories)
        if entry is None:
            for stage in categories:
                technique = self.vocab.get(stage, key)
                if technique is not None:
                    entry = self.data.catalogue.find(technique.id, (stage,))
                if entry is not None:
                    break
        return None if entry is None else self._out(entry)

    def search(
        self,
        *,
        category: str | None = None,
        q: str | None = None,
        complexity: Complexity | None = None,
        latency: Latency | None = None,
        cost: Cost | None = None,
        accuracy_tier: Accuracy | None = None,
        requires_llm: bool | None = None,
        requires_gpu: bool | None = None,
    ) -> list[StrategyOut]:
        """The catalogue entries matching every given condition, in catalogue order. `q` is a
        case-insensitive substring of the name, summary or guidance."""
        wanted = {
            "category": category,
            "complexity": complexity,
            "latency": latency,
            "cost": cost,
            "accuracy_tier": accuracy_tier,
            "requires_llm": requires_llm,
            "requires_gpu": requires_gpu,
        }
        needle = (q or "").strip().casefold()
        return [
            self._out(entry)
            for entry in self.data.catalogue.entries
            if all(v is None or getattr(entry, k) == v for k, v in wanted.items())
            and needle in entry.search_text()
        ]

    def pairs(self, ref: str, category: str | None = None) -> list[StrategyOut] | None:
        """The entries an entry pairs with, or None when the entry is unknown."""
        entry = self.get(ref, category)
        if entry is None:
            return None
        found = (self.get(other) for other in entry.pairs_with)
        return [other for other in found if other is not None]

    def tree(self, category: str) -> dict[str, Any] | None:
        """The decision tree, each leaf with its name and availability; None for another value."""
        for known, root in self.data.trees.items():
            if known == category:
                return self._node(known, root)
        return None

    def _node(self, category: Category, node: Question | Leaf) -> dict[str, Any]:
        if isinstance(node, Question):
            return {
                "question": node.question,
                "options": [
                    {"answer": o.answer, "next": self._node(category, o.next)} for o in node.options
                ],
            }
        entry = self.get(node.leaf, category)
        assert entry is not None  # checked by load()
        return {
            "leaf": node.leaf,
            "reason": node.reason,
            "name": entry.name,
            "available": entry.available,
            "unavailable_reason": entry.unavailable_reason,
        }
