"""Datasets (X-BEN-01) and the `dataset.synthesize` job (X-BEN-02).

Evidence resolution: for a project dataset, quotes are matched in the extracted text of the
project's documents by original filename (`bench.golden`), and `spans` are stored with the items.
The synthesize job reads the project's ready documents, generates items (offline or with the
model, labelled in the result) and stores them as a `synthetic` dataset.
"""

import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import anyio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.bench import synth
from retrivex.bench.golden import GoldenItem, evidence_limit_problem, resolve_items
from retrivex.config import Settings
from retrivex.db.models.dataset import TestDataset
from retrivex.db.models.document import Document
from retrivex.db.models.project import Project
from retrivex.db.models.user import User
from retrivex.errors import AppError, ErrorCode
from retrivex.jobs import queue
from retrivex.jobs.worker import JobContext, register
from retrivex.providers.llm.base import get_llm
from retrivex.schemas.datasets import SynthesizeRequest, UnresolvedEvidence
from retrivex.services import project_jobs, quota, text_limits

logger = logging.getLogger(__name__)

JOB_KIND = quota.SYNTHESIS_KIND
DEFAULT_NAME = "Synthetic questions"
MAX_NAMES_LISTED = 10


@dataclass(frozen=True)
class ProjectCorpus:
    """The project's documents with extracted text, by original filename.

    Evidence names a document only by filename, and filenames are not unique. `texts` holds the
    first upload of each name and `ids` the documents carrying exactly that text (identical copies
    count as one). A name in `ambiguous` is shared by documents with different text, so evidence
    cannot be tied to one of them.
    """

    texts: dict[str, str]
    ids: dict[str, set[uuid.UUID]]
    ambiguous: frozenset[str]

    def names_by_id(self) -> dict[uuid.UUID, str]:
        """The documents evidence can point at; a chunk of any other document is never relevant."""
        return {doc_id: name for name, ids in self.ids.items() for doc_id in ids}


async def project_corpus(session: AsyncSession, project_id: uuid.UUID) -> ProjectCorpus:
    rows = (
        await session.execute(
            select(Document.id, Document.original_filename, Document.extracted_text)
            .where(Document.project_id == project_id, Document.extracted_text.is_not(None))
            .order_by(Document.original_filename, Document.created_at, Document.id)
        )
    ).all()
    texts: dict[str, str] = {}
    ids: dict[str, set[uuid.UUID]] = {}
    ambiguous: set[str] = set()
    for doc_id, name, text in rows:
        if not text:
            continue
        if texts.setdefault(name, text) == text:
            ids.setdefault(name, set()).add(doc_id)
        else:
            ambiguous.add(name)
    return ProjectCorpus(texts=texts, ids=ids, ambiguous=frozenset(ambiguous))


async def project_texts(session: AsyncSession, project_id: uuid.UUID) -> dict[str, str]:
    """Extracted text of the project's documents that have any (original filename -> text)."""
    return (await project_corpus(session, project_id)).texts


def refuse_ambiguous(names: Iterable[str | None], ambiguous: frozenset[str]) -> None:
    """400 naming the files when one of `names` is shared by different documents."""
    shared = sorted({name for name in names if name in ambiguous} - {None})
    if not shared:
        return
    listed = ", ".join(repr(name) for name in shared[:MAX_NAMES_LISTED])
    raise AppError(
        ErrorCode.BAD_REQUEST,
        f"Different documents of the project share the file name {listed}, so it does not say "
        "which one is meant: delete one, or upload it under another name",
        details={"reason": "ambiguous_document_name", "documents": shared[:MAX_NAMES_LISTED]},
    )


def evidence_documents(items: Iterable[GoldenItem]) -> set[str | None]:
    """The filenames that spans are resolved in."""
    return {item.doc for item in items if item.evidence}


async def prepare_items(
    session: AsyncSession, project_id: uuid.UUID | None, items: list[GoldenItem]
) -> tuple[list[dict[str, Any]], list[UnresolvedEvidence]]:
    """JSON rows to store, with spans resolved against the project's documents when there is a
    project, plus the evidence quotes that were not found. Duplicate item ids are a 400."""
    ids = [item.id for item in items]
    if len(set(ids)) != len(ids):
        raise AppError(ErrorCode.BAD_REQUEST, "Item ids must be unique")
    problem = evidence_limit_problem(items)
    if problem is not None:
        raise AppError(ErrorCode.BAD_REQUEST, problem, details={"reason": "evidence_limit"})
    unresolved: list[UnresolvedEvidence] = []
    if project_id is not None:
        corpus = await project_corpus(session, project_id)
        refuse_ambiguous(evidence_documents(items), corpus.ambiguous)
        resolution = await anyio.to_thread.run_sync(resolve_items, items, corpus.texts)
        items = resolution.items
        unresolved = [
            UnresolvedEvidence(item_id=i, quote_index=q) for i, q in resolution.unresolved
        ]
    return [item.model_dump(mode="json") for item in items], unresolved


def stored_items(dataset: TestDataset) -> list[GoldenItem]:
    return [GoldenItem.model_validate(row) for row in dataset.items]


# -- the synthesize job ----------------------------------------------------------------------------


async def enqueue_synthesis(
    session: AsyncSession,
    settings: Settings,
    user: User,
    project: Project,
    body: SynthesizeRequest,
) -> uuid.UUID:
    """400 when the project has no extracted text or too much; 409 while a synthesis of it is
    running."""
    await text_limits.require_text_size(session, settings, project.id, action="write questions on")
    if not await project_texts(session, project.id):
        raise AppError(ErrorCode.BAD_REQUEST, "The project has no processed documents")
    # Under the lock, so that two requests cannot both take the last place.
    await quota.lock_datasets(session, user.id)
    await project_jobs.refuse_second_job(
        session, project.id, JOB_KIND, "A synthesis for this project is already queued or running"
    )
    await quota.require_dataset_room(session, settings, user.id, pending=JOB_KIND)
    job = await queue.enqueue(
        session,
        owner_id=user.id,
        kind=JOB_KIND,
        payload={
            "project_id": str(project.id),
            "n": body.n,
            "mode": body.mode,
            "name": body.name or DEFAULT_NAME,
        },
        max_attempts=1,
    )
    return job.id


def resolve_mode(mode: str, provider: str) -> str:
    """`auto` is `llm` for a real provider and `offline` for the fake one."""
    if mode == "auto":
        return "offline" if provider == "fake" else "llm"
    return mode


def _stored_result(
    ctx: JobContext, stored: TestDataset, project_id: uuid.UUID, n: int
) -> dict[str, Any]:
    """The result of a job whose dataset an earlier run of it stored. What that run spent went
    with it, so it is left out."""
    provider = get_llm(ctx.settings).provider
    mode = resolve_mode(str(ctx.payload.get("mode", "auto")), provider)
    return {
        "dataset_id": str(stored.id),
        "project_id": str(project_id),
        "name": stored.name,
        "requested": n,
        "count": len(stored.items),
        "status": "ok" if len(stored.items) >= n else "partial",
        "mode": mode,
        "provider": provider if mode == "llm" else "offline",
        "errors": [],
    }


@register(JOB_KIND)
async def synthesize_dataset(ctx: JobContext) -> dict[str, Any] | None:
    """Payload `{project_id, n, mode, name}`.

    Result: `{dataset_id, project_id, name, requested, count, mode, provider, rejected, llm_calls,
    prompt_tokens, completion_tokens, cost_usd, errors, status}` where `status` is `ok` or
    `partial` (fewer items than requested). No item at all fails the job with the reason.
    """
    project_id = uuid.UUID(str(ctx.payload["project_id"]))
    n = int(ctx.payload["n"])
    name = str(ctx.payload.get("name") or DEFAULT_NAME)
    # One dataset per job, also when a stopped worker's job runs again.
    dataset_id = uuid.uuid5(ctx.job_id, "dataset")
    async with ctx.sessionmaker() as session:
        stored = await session.get(TestDataset, dataset_id)
        if stored is not None:
            return _stored_result(ctx, stored, project_id, n)
        # Before anything is paid for; the place is taken only when the questions are stored.
        await quota.require_dataset_room(session, ctx.settings, ctx.owner_id)
        await text_limits.require_text_size(
            session, ctx.settings, project_id, action="write questions on"
        )
        corpus = await project_corpus(session, project_id)
        groups = {
            doc: str(group)
            for doc, group in (
                await session.execute(
                    select(Document.original_filename, Document.file_type).where(
                        Document.project_id == project_id
                    )
                )
            ).all()
        }
    if not corpus.texts:
        raise AppError(ErrorCode.BAD_REQUEST, "The project has no processed documents")
    # A question about a shared name could not be tied to its document later.
    texts = {doc: text for doc, text in corpus.texts.items() if doc not in corpus.ambiguous}
    if not texts:
        refuse_ambiguous(corpus.ambiguous, corpus.ambiguous)
    left_out = [
        f"{doc}: left out, different documents share this file name"
        for doc in sorted(corpus.ambiguous)[:MAX_NAMES_LISTED]
    ]
    await ctx.raise_if_cancelled()

    llm = get_llm(ctx.settings)
    mode = resolve_mode(str(ctx.payload.get("mode", "auto")), llm.provider)
    if mode == "offline":
        items = await anyio.to_thread.run_sync(synth.generate_offline, texts, n, groups)
        result = synth.SynthesisResult(items=items, mode="offline", provider="offline")
    else:

        async def before_call(done: int, wanted: int) -> None:
            await ctx.raise_if_cancelled()
            await ctx.set_progress(min(90, 5 + 85 * done // max(wanted, 1)), "Generating")

        result = await synth.generate_with_llm(llm, texts, n, groups, before_call=before_call)
    result.errors = [*left_out, *result.errors]
    if not result.items:
        reasons = result.errors[len(left_out) :]
        detail = "; ".join([*reasons[:2], *reasons[2:][-1:]]) or "no usable sentences"
        raise AppError(ErrorCode.BAD_REQUEST, f"No questions could be generated ({detail})")
    await ctx.raise_if_cancelled()

    async with ctx.sessionmaker() as session:
        # The questions are already paid for and the job has one attempt: wait longer than a
        # request does.
        await quota.reserve_dataset(
            session, ctx.settings, ctx.owner_id, wait_seconds=60, own_job=ctx.job_id
        )
        dataset = TestDataset(
            id=dataset_id,
            owner_id=ctx.owner_id,
            project_id=project_id,
            name=name,
            description=f"Synthetic questions ({result.mode}, provider {result.provider})",
            items=[item.model_dump(mode="json") for item in result.items],
            source="synthetic",
        )
        session.add(dataset)
        await session.commit()
        dataset_id = dataset.id
    logger.info(
        "dataset synthesized",
        extra={"project_id": str(project_id), "items": len(result.items), "mode": result.mode},
    )
    return {
        "dataset_id": str(dataset_id),
        "project_id": str(project_id),
        "name": name,
        "requested": n,
        "count": len(result.items),
        "status": "ok" if len(result.items) >= n else "partial",
        "mode": result.mode,
        "provider": result.provider,
        "rejected": result.rejected,
        "llm_calls": result.llm_calls,
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "cost_usd": result.cost_usd,
        "errors": result.errors,
    }
