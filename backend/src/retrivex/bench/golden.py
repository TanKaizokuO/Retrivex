"""Golden set: load, resolve evidence quotes to character spans, decide chunk relevance (D20).

A golden item names the document and quotes the evidence verbatim. The quotes are resolved to
`spans` in the **extracted** text of that document (the text every chunker works on), with
whitespace-normalised matching and an offset map, so a quote that wraps over lines or pages still
resolves. Relevance is span based, so chunkers with different boundaries compare fairly:

    a chunk is relevant when its overlap with any span is at least 50% of that span's length

(`RELEVANCE_THRESHOLD`; documented in docs/decisions.md D20). An item with no evidence (an
unanswerable question) has no spans and no chunk is relevant to it. The labels in
`samples/golden/acme.jsonl` are agent-curated, not human labels; reports say so.
"""

import json
from array import array
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal, Protocol

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from retrivex.clip import MAX_LISTED_ERRORS, clipped

MIN_EVIDENCE_CHARS = 25
# Limits on what the API accepts. Datasets already stored are not held to them.
MAX_EVIDENCE_QUOTES = 20  # per item
MAX_QUOTE_CHARS = 4000
RELEVANCE_THRESHOLD = 0.5
MANIFEST_NAME = "manifest.json"
AMBIGUOUS_QUOTE = "evidence quote found more than once; quote a longer passage"

Source = Literal["curated", "synthetic"]


class GoldenError(ValueError):
    """A golden file or item that cannot be used; the message names the item, never its text."""


def _no_nul(value: str) -> str:
    # PostgreSQL cannot store it, so it would fail only at the commit, without naming anything.
    if "\x00" in value:
        raise ValueError("a NUL character cannot be stored")
    return value


# Text that is stored. A lone surrogate is refused by the string type itself.
Text = Annotated[str, AfterValidator(_no_nul)]


class Span(BaseModel):
    """A half-open character range `[start, end)` in the extracted text of `doc`."""

    model_config = ConfigDict(frozen=True)

    doc: Text
    start: int = Field(ge=0)
    end: int = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> "Span":
        if self.end <= self.start:
            raise ValueError("span end must be greater than start")
        return self

    @property
    def length(self) -> int:
        return self.end - self.start


class GoldenItem(BaseModel):
    """One question with its expected answer and verbatim evidence quotes.

    `doc` is the document's filename (None for an unanswerable question). `kind` is a free tag
    (lookup, multi_sentence, table, code, cross_section, unanswerable). `spans` is filled by
    `resolve_item` and is empty until then.
    """

    model_config = ConfigDict(extra="forbid")

    id: Text = Field(min_length=1, max_length=100)
    group: Text = Field(min_length=1, max_length=50)
    question: Text = Field(min_length=1)
    answer: Text = ""
    evidence: list[Text] = Field(default_factory=list)
    doc: Text | None = None
    source: Source = "curated"
    kind: Text | None = None
    spans: list[Span] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> "GoldenItem":
        for quote in self.evidence:
            if len(quote.strip()) < MIN_EVIDENCE_CHARS:
                raise ValueError(f"evidence quotes need at least {MIN_EVIDENCE_CHARS} characters")
        if self.evidence and not self.doc:
            raise ValueError("an item with evidence must name its doc")
        return self

    @property
    def answerable(self) -> bool:
        return bool(self.evidence)


# -- whitespace-normalised matching ------------------------------------------------------------


def normalize_with_map(text: str) -> tuple[str, list[int]]:
    """Collapse every whitespace run to one space and strip the ends.

    Returns the normalised text and `offsets`, where `offsets[i]` is the index in `text` of the
    character at index `i` of the normalised text.
    """
    chars: list[str] = []
    offsets: list[int] = []
    pending_space: int | None = None
    for index, char in enumerate(text):
        if char.isspace():
            if chars and pending_space is None:
                pending_space = index
            continue
        if pending_space is not None:
            chars.append(" ")
            offsets.append(pending_space)
            pending_space = None
        chars.append(char)
        offsets.append(index)
    return "".join(chars), offsets


def evidence_limit_problem(items: Iterable[GoldenItem]) -> str | None:
    """Why the evidence of some item is over the limits (naming the item, never its text)."""
    for item in items:
        if len(item.evidence) > MAX_EVIDENCE_QUOTES:
            return f"item {item.id!r} has more than {MAX_EVIDENCE_QUOTES} evidence quotes"
        if any(len(quote) > MAX_QUOTE_CHARS for quote in item.evidence):
            return f"item {item.id!r} has an evidence quote over {MAX_QUOTE_CHARS} characters"
    return None


class NormalisedText:
    """One document normalised once, to match many quotes against it."""

    def __init__(self, text: str) -> None:
        self.haystack, offsets = normalize_with_map(text)
        self._offsets = array("q", offsets)  # a list of ints would be several times larger

    def resolve(self, quote: str, *, doc: str = "") -> Span | None:
        """The span of the first occurrence of `quote` (whitespace-normalised), or None."""
        needle = normalize_with_map(quote)[0]
        found = self.haystack.find(needle) if needle else -1
        if found < 0:
            return None
        end = self._offsets[found + len(needle) - 1] + 1
        return Span(doc=doc, start=self._offsets[found], end=end)

    def repeats(self, quote: str) -> bool:
        """Whether `quote` occurs more than once (overlapping matches included)."""
        needle = normalize_with_map(quote)[0]
        first = self.haystack.find(needle) if needle else -1
        return first >= 0 and self.haystack.find(needle, first + 1) >= 0

    def count(self, quote: str) -> int:
        """How often `quote` occurs, overlapping matches included."""
        return _occurrences(self.haystack, normalize_with_map(quote)[0])


def resolve_quote(text: str, quote: str, *, doc: str = "") -> Span | None:
    """The span of the first occurrence of `quote` in `text` (whitespace-normalised), or None."""
    return NormalisedText(text).resolve(quote, doc=doc)


def _occurrences(haystack: str, needle: str) -> int:
    """How often `needle` starts in `haystack`, overlapping matches included."""
    count, found = 0, haystack.find(needle) if needle else -1
    while found >= 0:
        count, found = count + 1, haystack.find(needle, found + 1)
    return count


def count_quote(text: str, quote: str) -> int:
    """How often `quote` occurs in `text` (whitespace-normalised, overlaps counted)."""
    return NormalisedText(text).count(quote)


@dataclass(frozen=True)
class Resolution:
    """The outcome of resolving a set of items: the items with `spans`, and what did not match."""

    items: list[GoldenItem]
    unresolved: list[tuple[str, int]] = field(default_factory=list)  # (item id, quote index)
    # Quotes found more than once: their span is the first occurrence, which may not be the one
    # meant. Not part of `ok`; the benchmark refuses them.
    ambiguous: list[tuple[str, int]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.unresolved


def resolve_item(
    item: GoldenItem,
    texts: Mapping[str, str],
    documents: dict[str, NormalisedText] | None = None,
) -> tuple[GoldenItem, list[int]]:
    """`item` with `spans`, and the indexes of the quotes that were not found in its document.
    `documents` keeps the normalised documents between calls."""
    if not item.evidence:
        return item.model_copy(update={"spans": []}), []
    doc = item.doc or ""
    documents = {} if documents is None else documents
    if doc in texts and doc not in documents:
        documents[doc] = NormalisedText(texts[doc])
    document = documents.get(doc)
    spans: list[Span] = []
    missing: list[int] = []
    for index, quote in enumerate(item.evidence):
        span = None if document is None else document.resolve(quote, doc=doc)
        if span is None:
            missing.append(index)
        else:
            spans.append(span)
    return item.model_copy(update={"spans": spans}), missing


def resolve_items(items: Iterable[GoldenItem], texts: Mapping[str, str]) -> Resolution:
    """Resolve every item against `texts` (filename -> extracted text); never raises.

    Each document is normalised once. CPU-bound: async callers run it in a thread."""
    resolved: list[GoldenItem] = []
    unresolved: list[tuple[str, int]] = []
    ambiguous: list[tuple[str, int]] = []
    documents: dict[str, NormalisedText] = {}
    for item in items:
        done, missing = resolve_item(item, texts, documents)
        resolved.append(done)
        unresolved.extend((item.id, index) for index in missing)
        document = documents.get(item.doc or "")
        if document is None:
            continue
        ambiguous.extend(
            (item.id, index) for index, q in enumerate(item.evidence) if document.repeats(q)
        )
    return Resolution(items=resolved, unresolved=unresolved, ambiguous=ambiguous)


# -- relevance -----------------------------------------------------------


class ChunkLike(Protocol):
    """What `is_relevant` reads from a chunk: its document filename and character range."""

    @property
    def doc(self) -> str: ...
    @property
    def start_char(self) -> int: ...
    @property
    def end_char(self) -> int: ...


@dataclass(frozen=True)
class ChunkRange:
    """A minimal `ChunkLike` for callers that only have offsets."""

    doc: str
    start_char: int
    end_char: int


def overlap(start: int, end: int, span: Span) -> int:
    """Characters shared by `[start, end)` and `span`."""
    return max(0, min(end, span.end) - max(start, span.start))


def is_relevant(
    chunk: ChunkLike, spans: Sequence[Span], threshold: float = RELEVANCE_THRESHOLD
) -> bool:
    """True when `chunk` overlaps some span of its own document by at least `threshold` of that
    span's length. No spans (an unanswerable question) means nothing is relevant."""
    return any(
        span.doc == chunk.doc
        and overlap(chunk.start_char, chunk.end_char, span) >= threshold * span.length
        for span in spans
    )


# -- loading -----------------------------------------------------------


def parse_jsonl(content: str, *, default_source: Source = "curated") -> list[GoldenItem]:
    """Parse JSONL text into items. Blank lines are skipped; a bad line raises `GoldenError` that
    names the line number and the invalid fields only. Ids must be unique.

    Lines end at `\n` alone (a `\r` before it is white space to the parser): JSON allows U+2028,
    U+2029 and U+0085 unescaped inside a string, and `dump_jsonl` writes them so."""
    items: list[GoldenItem] = []
    seen: set[str] = set()
    for number, line in enumerate(content.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise GoldenError(f"line {number}: not valid JSON") from exc
        if not isinstance(data, dict):
            raise GoldenError(f"line {number}: expected a JSON object")
        data.setdefault("source", default_source)
        try:
            item = GoldenItem.model_validate(data)
        except ValidationError as exc:
            names = sorted({".".join(str(p) for p in e["loc"]) or "item" for e in exc.errors()})
            fields = ", ".join(clipped(name) for name in names[:MAX_LISTED_ERRORS])
            if len(names) > MAX_LISTED_ERRORS:
                fields += f", and {len(names) - MAX_LISTED_ERRORS} more"
            raise GoldenError(f"line {number}: invalid item ({fields})") from exc
        if item.id in seen:
            raise GoldenError(f"line {number}: duplicate id {item.id!r}")
        seen.add(item.id)
        items.append(item)
    return items


def load_golden(path: Path) -> list[GoldenItem]:
    """Read a golden JSONL file (UTF-8)."""
    return parse_jsonl(path.read_text(encoding="utf-8"))


def dump_jsonl(items: Iterable[GoldenItem]) -> str:
    """JSONL for `items` without the derived `spans`."""
    return "".join(
        json.dumps(item.model_dump(mode="json", exclude={"spans"}), ensure_ascii=False) + "\n"
        for item in items
    )


@dataclass(frozen=True)
class CorpusDoc:
    """One extracted corpus document: filename, manifest group and title, text and the metadata
    chunkers may use (the extractor's headings and pages, and the file type)."""

    name: str
    group: str
    title: str
    text: str
    metadata: dict[str, object] = field(default_factory=dict)


def load_corpus(corpus_dir: Path) -> list[CorpusDoc]:
    """Extract every document of the corpus manifest once, in manifest order, with the same
    extractor the API uses. The metadata has the file type, as a project run's chunkers get it."""
    from retrivex.ingest.extraction import extract_file
    from retrivex.ingest.validation import detect_file_type

    manifest = json.loads((corpus_dir / MANIFEST_NAME).read_text(encoding="utf-8"))
    docs: list[CorpusDoc] = []
    for entry in manifest["documents"]:
        name = str(entry["file"])
        extraction = extract_file(corpus_dir / name, detect_file_type(name), name)
        docs.append(
            CorpusDoc(
                name=name,
                group=str(entry["group"]),
                title=str(entry.get("title") or name),
                text=extraction.text,
                metadata={**extraction.metadata, "file_type": detect_file_type(name)},
            )
        )
    return docs


def check_groups(
    docs: Sequence[CorpusDoc],
    items: Sequence[GoldenItem],
    groups: Sequence[str] | None = None,
    *,
    require_answerable: bool = True,
) -> None:
    """Raise `GoldenError` when the items' groups do not fit the corpus. Only for golden sets
    written against a manifest (`bench run`, `ab`, `calibrate`): in the product a document's group
    is its file type, which items do not name.

    `groups` are the ones a sweep selects. With `require_answerable`, each of them (or each corpus
    group) needs an answerable item.
    """
    group_of = {d.name: d.group for d in docs}
    known = set(group_of.values())
    problems: list[str] = []

    def add(what: str, names: Sequence[str]) -> None:
        if names:
            more = f" (and {len(names) - 10} more)" if len(names) > 10 else ""
            problems.append(f"{what}: {', '.join(names[:10])}{more}")

    add("items whose group is not a corpus group", [i.id for i in items if i.group not in known])
    add(
        "items whose document belongs to another group",
        [i.id for i in items if i.doc in group_of and group_of[i.doc] != i.group],
    )
    add("sweep groups not in the corpus", sorted(set(groups or ()) - known))
    if require_answerable:
        wanted = known if groups is None else known & set(groups)
        add(
            "groups without an answerable item",
            sorted(wanted - {i.group for i in items if i.answerable}),
        )
    if problems:
        raise GoldenError("; ".join(problems))


def load_corpus_texts(corpus_dir: Path) -> dict[str, str]:
    """Extracted text of every document in the corpus manifest (filename -> text)."""
    return {doc.name: doc.text for doc in load_corpus(corpus_dir)}


def corpus_groups(corpus_dir: Path) -> dict[str, str]:
    """Filename -> group, from the corpus manifest."""
    manifest = json.loads((corpus_dir / MANIFEST_NAME).read_text(encoding="utf-8"))
    return {str(entry["file"]): str(entry["group"]) for entry in manifest["documents"]}
