"""Embedding model recommendation by document type (spec F-EMB-07).

Each model is scored by how many of its `best_for` tags match the tags of the document type; ties
are broken by quality tier (premium 3, standard 2, baseline 1), then models that can run right now
come first, then the id. A document type we do not know is used verbatim as a tag.
"""

from dataclasses import dataclass
from typing import Any

# Tags use the vocabulary of `best_for` in the catalogue.
DOC_TYPE_TAGS: dict[str, tuple[str, ...]] = {
    "legal": ("long_documents", "high_accuracy", "english"),
    "contract": ("long_documents", "high_accuracy", "english"),
    "financial": ("long_documents", "high_accuracy", "english"),
    "medical": ("high_accuracy", "english"),
    "scientific": ("high_accuracy", "english", "retrieval"),
    "research": ("high_accuracy", "english", "retrieval"),
    "technical": ("retrieval", "english", "general"),
    "documentation": ("retrieval", "english", "general"),
    "code": ("retrieval", "general"),
    "support": ("low_cost", "english", "retrieval"),
    "faq": ("low_cost", "english", "retrieval"),
    "multilingual": ("multilingual", "general"),
    "general": ("general",),
    "demo": ("offline", "demo"),
    # File types (a project's dominant_doc_type) are accepted too.
    "pdf": ("long_documents", "general"),
    "docx": ("english", "general"),
    "md": ("english", "general"),
    "txt": ("english", "general"),
    "html": ("english", "general"),
}

QUALITY_RANK = {"premium": 3, "standard": 2, "baseline": 1}


@dataclass(frozen=True)
class Scored:
    entry: dict[str, Any]
    score: int
    matched: tuple[str, ...]


def tags_for(doc_type: str) -> tuple[tuple[str, ...], bool]:
    """(tags, known) for a document type; unknown types map to themselves, lowercased."""
    key = doc_type.strip().lower()
    known = DOC_TYPE_TAGS.get(key)
    return (known, True) if known is not None else ((key,), False)


def rank(entries: list[dict[str, Any]], tags: tuple[str, ...]) -> list[Scored]:
    """Catalogue entries (as from `list_catalogue`) ranked for the given tags."""
    scored: list[Scored] = []
    for entry in entries:
        matched = tuple(tag for tag in entry["best_for"] if tag in tags)
        scored.append(Scored(entry, len(matched), matched))
    scored.sort(
        key=lambda s: (
            -s.score,
            -QUALITY_RANK.get(s.entry["quality_tier"], 0),
            not s.entry["available"],
            s.entry["id"],
        )
    )
    return scored
