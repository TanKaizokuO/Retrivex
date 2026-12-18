"""Sample test queries for a project (F-PRJ-03).

Order of sources until 8 unique queries exist: `ai_profile` (queries stored in the project's content
profile), `content_sample` (the first sentence longer than 15 characters of the project's chunks, or
of its document text when nothing is chunked yet, cut to 150 characters), `doc_type` (generic
questions for the dominant document type). A project without documents gets an empty list.
"""

import re
import uuid
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.db.models.chunk import Chunk
from retrivex.db.models.document import Document
from retrivex.db.models.project import Project
from retrivex.schemas.datasets import SampleQuery

MAX_QUERIES = 8
MIN_SENTENCE_CHARS = 15  # the sentence must be longer than this
MAX_QUERY_CHARS = 150
Source = Literal["ai_profile", "content_sample", "doc_type"]

GENERIC_QUERIES = (
    "What is this document about?",
    "What are the main points?",
    "Which terms are defined here?",
    "What are the key numbers or dates?",
)
DOC_TYPE_QUERIES: dict[str, tuple[str, ...]] = {
    "pdf": (
        "What does the summary of this report say?",
        "Which figures or tables are discussed?",
        "What conclusions or recommendations are given?",
        "Who is the author and when was it written?",
    ),
    "docx": (
        "What are the main sections of this document?",
        "Which steps or rules does it describe?",
        "Who should I contact and how?",
        "What deadlines or limits are mentioned?",
    ),
    "md": (
        "How do I get started?",
        "What options or settings can I configure?",
        "Which errors can occur and what do they mean?",
        "What are the limits or defaults?",
    ),
    "txt": GENERIC_QUERIES,
    "code": (
        "What does this function do?",
        "Which errors can this code raise?",
        "What are the default values?",
        "How is this class used?",
    ),
    "csv": (
        "Which columns does this table have?",
        "What is the highest or lowest value?",
        "Which rows mention a given name?",
        "How many records are there?",
    ),
    "json": (
        "Which fields does this record have?",
        "What are the configured values?",
        "Which keys are nested under settings?",
        "What does this field mean?",
    ),
    "html": (
        "What is the title of this page?",
        "Which links or sections does it have?",
        "What is the main message of the page?",
        "What contact details are given?",
    ),
}

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
_LEADING_MARKUP = re.compile(r"^(?:[#>*\-+\s]+|\d+(?:\.\d+)*[.)]?\s+)")


def first_sentence(text: str) -> str | None:
    """First sentence longer than 15 characters (list, heading and table marks removed), cut to
    150 characters; None when there is none."""
    for raw in _SENTENCE_SPLIT.split(text):
        if raw.lstrip().startswith(("|", "```")):
            continue
        sentence = _LEADING_MARKUP.sub("", raw.strip()).strip()
        if len(sentence) > MIN_SENTENCE_CHARS:
            return sentence[:MAX_QUERY_CHARS].rstrip()
    return None


def profile_queries(profile: dict[str, Any] | None) -> list[str]:
    """Queries stored in the AI content profile (`sample_queries`, plain strings or `{query}`)."""
    if not profile:
        return []
    raw = profile.get("sample_queries") or profile.get("queries") or []
    out: list[str] = []
    for entry in raw if isinstance(raw, list) else []:
        value = entry.get("query") if isinstance(entry, dict) else entry
        if isinstance(value, str) and value.strip():
            out.append(value.strip()[:MAX_QUERY_CHARS])
    return out


def doc_type_queries(doc_type: str | None) -> list[str]:
    if doc_type is None:
        return []
    return list(DOC_TYPE_QUERIES.get(doc_type, GENERIC_QUERIES))


def spread(items: list[str], count: int) -> list[str]:
    """`count` items spread evenly over `items` (all of them when there are fewer)."""
    if len(items) <= count:
        return items
    return [items[i * len(items) // count] for i in range(count)]


def collect(
    profile: list[str], samples: list[str], doc_type: list[str], limit: int = MAX_QUERIES
) -> list[SampleQuery]:
    """Merge the three sources in order, dropping duplicates (case-insensitive), at most `limit`."""
    out: list[SampleQuery] = []
    seen: set[str] = set()
    for source, queries in (
        ("ai_profile", profile),
        ("content_sample", samples),
        ("doc_type", doc_type),
    ):
        for query in queries:
            key = " ".join(query.casefold().split())
            if key in seen:
                continue
            seen.add(key)
            out.append(SampleQuery(query=query, source=source))
            if len(out) == limit:
                return out
    return out


async def _content_samples(session: AsyncSession, project_id: uuid.UUID) -> list[str]:
    rows = (
        await session.execute(
            select(Chunk.text)
            .join(Document, Document.id == Chunk.document_id)
            .where(Document.project_id == project_id)
            .order_by(Document.original_filename, Document.id, Chunk.chunk_index)
        )
    ).scalars()
    texts = list(rows)
    if not texts:
        texts = [
            t
            for t in (
                await session.execute(
                    select(Document.extracted_text)
                    .where(Document.project_id == project_id, Document.extracted_text.is_not(None))
                    .order_by(Document.original_filename, Document.id)
                )
            ).scalars()
            if t
        ]
    sentences: list[str] = []
    for text in texts:
        sentence = first_sentence(text)
        if sentence is not None and sentence not in sentences:
            sentences.append(sentence)
    return spread(sentences, MAX_QUERIES)


async def sample_queries(session: AsyncSession, project: Project) -> list[SampleQuery]:
    """The project's sample queries (at most 8, no duplicates)."""
    has_documents = (
        await session.execute(select(Document.id).where(Document.project_id == project.id).limit(1))
    ).first() is not None
    if not has_documents:
        return []
    return collect(
        profile_queries(project.content_profile),
        await _content_samples(session, project.id),
        doc_type_queries(project.dominant_doc_type),
    )
