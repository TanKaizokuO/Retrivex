"""Project retrieval self-test (F-PRJ-04), the `project.validate` job.

Up to 10 synthetic questions are cut from the project's own documents (offline, deterministic:
no model call) and run through the product query service. A question is a hit when a chunk in the
top 5 covers its evidence sentence. The grade is A (hit@5 >= 0.9), B (>= 0.75), C (>= 0.5) or D.
"""

import logging
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.bench import synth
from retrivex.bench.golden import ChunkRange, GoldenItem, is_relevant
from retrivex.config import Settings
from retrivex.db.models.project import Project
from retrivex.db.models.user import User
from retrivex.errors import AppError, ErrorCode
from retrivex.jobs import queue
from retrivex.jobs.worker import JobContext, register
from retrivex.providers.errors import ProviderError, ProviderUnavailable
from retrivex.services import (
    dataset_service,
    embedding_service,
    project_jobs,
    query_service,
    text_limits,
)

logger = logging.getLogger(__name__)

JOB_KIND = "project.validate"
QUESTIONS = 10
TOP_K = 5
METHOD = "hybrid"
GRADES: tuple[tuple[float, str], ...] = ((0.9, "A"), (0.75, "B"), (0.5, "C"))


def grade(hit_rate: float) -> str:
    for threshold, letter in GRADES:
        if hit_rate >= threshold:
            return letter
    return "D"


def _result(status: str, message: str | None, model_id: str, **values: Any) -> dict[str, Any]:
    return {
        "status": status,
        "message": message,
        "grade": None,
        "hit_rate_at_5": None,
        "mrr": None,
        "tests_run": 0,
        "tests_failed": 0,
        "source_chunks_found": 0,
        "method": METHOD,
        "top_k": TOP_K,
        "embedding_model": model_id,
        "embedding_provider": None,
        "errors": [],
        "details": [],
        **values,
    }


async def _test_item(
    session: AsyncSession,
    settings: Settings,
    project: Project,
    item: GoldenItem,
    names: Mapping[uuid.UUID, str],
) -> tuple[dict[str, Any], str]:
    """(one `details` row, embedding provider). `names` holds the documents the item's span can
    be in (by id, so another document of the same name is a miss)."""
    outcome = await query_service.run_query(
        session,
        settings,
        project,
        query_service.QueryParams(query=item.question, method=METHOD, top_k=TOP_K),
    )
    rank = next(
        (
            position
            for position, c in enumerate(outcome.chunks, start=1)
            if is_relevant(
                ChunkRange(names.get(c.document_id, ""), c.start_char, c.end_char),
                item.spans or [],
            )
        ),
        None,
    )
    detail = {
        "query": item.question,
        "document": item.doc,
        "source_chunk_found": rank is not None,
        "source_rank": rank,
        "top_score": round(outcome.chunks[0].score, 4) if outcome.chunks else None,
    }
    return detail, outcome.embedding_provider


async def validate_project(
    session: AsyncSession,
    settings: Settings,
    project: Project,
    *,
    before_each: Callable[[int, int], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """`status` is `ok`, `insufficient_data` (nothing to test, `message` says why) or `error`
    (every query failed to embed). Failed queries are counted and listed by reason in `errors`
    and are not part of the hit rate."""
    model_id, _ = query_service.resolve_model(project, None, settings)
    await text_limits.require_text_size(session, settings, project.id, action="test")
    corpus = await dataset_service.project_corpus(session, project.id)
    texts, names = corpus.texts, corpus.names_by_id()
    if not texts:
        return _result("insufficient_data", "The project has no processed documents", model_id)
    if await embedding_service.count_embedded(session, project.id, model_id) == 0:
        return _result("insufficient_data", "No embedded chunks found", model_id)
    items = await anyio.to_thread.run_sync(synth.generate_offline, texts, QUESTIONS)
    if not items:
        return _result("insufficient_data", "The documents give no test questions", model_id)

    details: list[dict[str, Any]] = []
    errors: Counter[str] = Counter()
    provider: str | None = None
    for done, item in enumerate(items):
        if before_each is not None:
            await before_each(done, len(items))
        try:
            detail, provider = await _test_item(session, settings, project, item, names)
        except (ProviderError, ProviderUnavailable) as exc:
            errors[str(getattr(exc, "reason", None) or "provider_error")] += 1
            continue
        details.append(detail)

    failed = sum(errors.values())
    listed = [{"reason": reason, "count": count} for reason, count in sorted(errors.items())]
    if not details:
        logger.warning("retrieval self-test failed", extra={"project_id": str(project.id)})
        return _result(
            "error",
            "The test queries could not be embedded",
            model_id,
            tests_failed=failed,
            errors=listed,
        )
    ranks = [d["source_rank"] for d in details if d["source_rank"] is not None]
    hit_rate = len(ranks) / len(details)
    return _result(
        "ok",
        f"{failed} test queries could not be embedded" if failed else None,
        model_id,
        grade=grade(hit_rate),
        hit_rate_at_5=round(hit_rate, 4),
        mrr=round(sum(1 / r for r in ranks) / len(details), 4),
        tests_run=len(details),
        tests_failed=failed,
        source_chunks_found=len(ranks),
        embedding_provider=provider,
        errors=listed,
        details=details,
    )


async def enqueue_validation(
    session: AsyncSession, settings: Settings, user: User, project: Project
) -> uuid.UUID:
    """409 while a self-test of the project is queued or running, 400 when it has too much
    text."""
    await text_limits.require_text_size(session, settings, project.id, action="test")
    await project_jobs.refuse_second_job(
        session, project.id, JOB_KIND, "A self-test of this project is already queued or running"
    )
    job = await queue.enqueue(
        session,
        owner_id=user.id,
        kind=JOB_KIND,
        payload={"project_id": str(project.id)},
        max_attempts=1,
    )
    return job.id


@register(JOB_KIND)
async def validate_project_job(ctx: JobContext) -> dict[str, Any] | None:
    """Payload `{project_id}`; the result is `validate_project`'s."""
    project_id = uuid.UUID(str(ctx.payload["project_id"]))
    await ctx.raise_if_cancelled()

    async def progress(done: int, total: int) -> None:
        await ctx.raise_if_cancelled()
        await ctx.set_progress(min(95, 10 + 85 * done // total), "Testing retrieval")

    async with ctx.sessionmaker() as session:
        project = await session.get(Project, project_id)
        if project is None or project.owner_id != ctx.owner_id:
            raise AppError(ErrorCode.NOT_FOUND, "Project not found")
        result = await validate_project(session, ctx.settings, project, before_each=progress)
    return {"project_id": str(project_id), **result}
