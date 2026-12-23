"""Datasets (X-BEN-01) and the `dataset.synthesize` job (X-BEN-02).

Evidence resolution: for a project dataset, quotes are matched in the extracted text of the
project's documents by original filename (`bench.golden`), and `spans` are stored with the items.
The synthesize job reads the project's ready documents, generates items (offline or with the
model, labelled in the result) and stores them as a `synthetic` dataset.
"""

import logging
import uuid
from typing import Any

import anyio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.bench import synth
from retrivex.bench.golden import GoldenItem, evidence_limit_problem, resolve_items
from retrivex.db.models.dataset import TestDataset
from retrivex.db.models.document import Document
from retrivex.db.models.job import Job
from retrivex.db.models.project import Project
from retrivex.db.models.user import User
from retrivex.errors import AppError, ErrorCode
from retrivex.jobs import queue
from retrivex.jobs.worker import JobContext, register
from retrivex.providers.llm.base import get_llm
from retrivex.schemas.datasets import SynthesizeRequest, UnresolvedEvidence

logger = logging.getLogger(__name__)

JOB_KIND = "dataset.synthesize"
DEFAULT_NAME = "Synthetic questions"


async def project_texts(session: AsyncSession, project_id: uuid.UUID) -> dict[str, str]:
    """Extracted text of the project's documents that have any (original filename -> text)."""
    rows = (
        await session.execute(
            select(Document.original_filename, Document.extracted_text)
            .where(Document.project_id == project_id, Document.extracted_text.is_not(None))
            .order_by(Document.original_filename, Document.id)
        )
    ).all()
    texts: dict[str, str] = {}
    for name, text in rows:
        if text and name not in texts:
            texts[name] = text
    return texts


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
        texts = await project_texts(session, project_id)
        resolution = await anyio.to_thread.run_sync(resolve_items, items, texts)
        items = resolution.items
        unresolved = [
            UnresolvedEvidence(item_id=i, quote_index=q) for i, q in resolution.unresolved
        ]
    return [item.model_dump(mode="json") for item in items], unresolved


def stored_items(dataset: TestDataset) -> list[GoldenItem]:
    return [GoldenItem.model_validate(row) for row in dataset.items]


# -- the synthesize job ----------------------------------------------------------------------------


async def enqueue_synthesis(
    session: AsyncSession, user: User, project: Project, body: SynthesizeRequest
) -> uuid.UUID:
    """400 when the project has no extracted text; 409 while a synthesis of it is running."""
    if not await project_texts(session, project.id):
        raise AppError(ErrorCode.BAD_REQUEST, "The project has no processed documents")
    active = (
        await session.execute(
            select(Job.id).where(
                Job.kind == JOB_KIND,
                Job.status.in_(("queued", "running")),
                Job.payload["project_id"].astext == str(project.id),
            )
        )
    ).first()
    if active is not None:
        raise AppError(
            ErrorCode.ALREADY_EXISTS,
            "A synthesis for this project is already queued or running",
            details={"resource": "job", "id": str(active[0])},
        )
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
    async with ctx.sessionmaker() as session:
        texts = await project_texts(session, project_id)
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
    if not texts:
        raise AppError(ErrorCode.BAD_REQUEST, "The project has no processed documents")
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
    if not result.items:
        detail = "; ".join(result.errors[:3]) or "no usable sentences"
        raise AppError(ErrorCode.BAD_REQUEST, f"No questions could be generated ({detail})")
    await ctx.raise_if_cancelled()

    async with ctx.sessionmaker() as session:
        dataset = TestDataset(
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
