"""Pipeline runs: queueing, the `pipeline.run` job and reading them back (F-PRJ-08, F-PIP-01).

A run executes the graph of one stored pipeline version. Its row holds the state of every node,
written after each change under the job's lease, and the checkpoints a resume starts from. The run
never stays `running`: the handler ends it, or the queue's hook does when the job ends without the
handler (cancelled, or its worker stopped).

Lock order: job, run, pipeline; `start_run` takes project, then pipeline, and no job row.
Execution logs and the application log hold ids, codes, counts and timings, never the query,
chunk text or answers.
"""

import logging
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.config import Settings
from retrivex.db.models.chunk import Chunk, ChunkEmbedding
from retrivex.db.models.document import Document
from retrivex.db.models.pipeline import ExecutionLog, Pipeline, PipelineRun, PipelineVersion
from retrivex.db.models.project import Project
from retrivex.db.models.user import User
from retrivex.errors import AppError, ErrorCode
from retrivex.jobs import queue
from retrivex.jobs.worker import JobCancelledError, JobContext, register
from retrivex.pipeline import nodes
from retrivex.pipeline.runner import ENDED, NodeState, RunContext, run_graph
from retrivex.pipeline.schema import Node, PipelineGraph, SourceNode
from retrivex.recommend.vocabulary import NODE_TYPES
from retrivex.schemas.pipelines import (
    PipelineRunOut,
    PipelineRunRequest,
    PipelineRunSummaryOut,
    RunLogOut,
)
from retrivex.services import call_estimates, index_guard, pipeline_store
from retrivex.usage import UsageLedger

logger = logging.getLogger(__name__)

RUN_KIND = index_guard.PIPELINE_RUN_KIND
ACTIVE_RUN_STATUSES = ("pending", "running")
MAX_LOGS = 100
MAX_ERROR_CHARS = 2000
INTERRUPTED = "The job stopped before the run finished"


def _now() -> datetime:
    return datetime.now(UTC)


def _log(
    run: PipelineRun,
    message: str,
    *,
    level: str = "info",
    node_id: str | None = None,
    node_type: str | None = None,
    **details: Any,
) -> ExecutionLog:
    return ExecutionLog(
        pipeline_id=run.pipeline_id,
        pipeline_version_id=run.pipeline_version_id,
        run_id=run.id,
        node_id=node_id,
        node_type=node_type,
        level=level,
        message=message,
        details=details,
        created_at=_now(),
    )


def _set_pipeline_status(run: PipelineRun, status: str) -> Any:
    """The status of the pipeline, unless it was edited since: the run says nothing of the new
    graph, which stays a `draft`."""
    version = select(PipelineVersion.version_number).where(
        PipelineVersion.id == run.pipeline_version_id
    )
    return (
        update(Pipeline)
        .where(Pipeline.id == run.pipeline_id, Pipeline.version == version.scalar_subquery())
        .values(status=status)
    )


# -- queueing -------------------------------------------------------------------------------------


async def document_facts(
    session: AsyncSession, user_id: uuid.UUID, project_id: uuid.UUID, graph: PipelineGraph
) -> list[call_estimates.DocumentFacts]:
    """What the estimate needs to know of the documents the source node selects."""
    source = next(n for n in graph.nodes if isinstance(n, SourceNode))
    stmt = select(Document.id, func.char_length(func.coalesce(Document.extracted_text, ""))).where(
        Document.project_id == project_id,
        Document.owner_id == user_id,
        Document.status == "ready",
    )
    if source.config.mode == "documents":
        stmt = stmt.where(Document.id.in_(source.config.document_ids))
    chars = {row[0]: row[1] for row in await session.execute(stmt)}

    chunked: dict[uuid.UUID, set[tuple[str, int, int]]] = {}
    counts: dict[uuid.UUID, int] = {}
    stored = await session.execute(
        select(
            Chunk.document_id,
            Chunk.chunking_method,
            Chunk.chunk_size,
            Chunk.chunk_overlap,
            func.count(),
        )
        .where(Chunk.document_id.in_(chars))
        .group_by(Chunk.document_id, Chunk.chunking_method, Chunk.chunk_size, Chunk.chunk_overlap)
    )
    for document_id, method, size, overlap, count in stored:
        chunked.setdefault(document_id, set()).add((method, size, overlap))
        counts[document_id] = counts.get(document_id, 0) + count

    embedded: dict[uuid.UUID, dict[str, int]] = {}
    rows = await session.execute(
        select(Chunk.document_id, ChunkEmbedding.model_id, func.count())
        .join(ChunkEmbedding, ChunkEmbedding.chunk_id == Chunk.id)
        .where(Chunk.document_id.in_(chars))
        .group_by(Chunk.document_id, ChunkEmbedding.model_id)
    )
    for document_id, model_id, count in rows:
        embedded.setdefault(document_id, {})[model_id] = count

    return [
        call_estimates.DocumentFacts(
            id=document_id,
            chars=length,
            chunked_as=frozenset(chunked.get(document_id, ())),
            chunks=counts.get(document_id, 0),
            embedded=embedded.get(document_id, {}),
        )
        for document_id, length in chars.items()
    ]


async def start_run(
    session: AsyncSession,
    settings: Settings,
    ledger: UsageLedger,
    user: User,
    pipeline: Pipeline,
    body: PipelineRunRequest,
) -> PipelineRun:
    """Queue a run of the pipeline's current version; the run and its job commit together.

    404 for a project that is not the caller's, 400 `invalid_pipeline` or `query_required`, the
    cap's errors when the estimate cannot fit today, 409 `index_busy` or `run_active`.
    """
    project: Project | None = None
    project_id = body.project_id or pipeline.project_id
    if project_id is not None:
        project = await pipeline_store.check_project(session, user, project_id)
        # Project first, then pipeline: from here to the commit neither can change under us.
        await index_guard.require_idle_index(session, project.id)
    pipeline = await pipeline_store.get_pipeline(session, user, pipeline.id, lock=True)
    await session.refresh(pipeline)

    raw = {key: getattr(pipeline, key) for key in pipeline_store.GRAPH_KEYS}
    report = await pipeline_store.validate(session, settings, user, raw, project_id, for_run=True)
    if not report.valid or project is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "The pipeline cannot run",
            details={"reason": "invalid_pipeline", "errors": report.as_dict()["errors"]},
        )
    graph = PipelineGraph.model_validate(raw)
    query = (body.query or "").strip()
    if not query:
        raise AppError(
            ErrorCode.BAD_REQUEST, "A query is needed", details={"reason": "query_required"}
        )
    facts = await document_facts(session, user.id, project.id, graph)
    calls = call_estimates.pipeline_calls(settings, project, graph, facts)
    await ledger.require(user.id, calls)

    active = (
        await session.execute(
            select(PipelineRun.id)
            .where(
                PipelineRun.pipeline_id == pipeline.id,
                PipelineRun.status.in_(ACTIVE_RUN_STATUSES),
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if active is not None:
        raise AppError(
            ErrorCode.ALREADY_EXISTS,
            "This pipeline is already queued or running",
            details={"reason": "run_active", "resource": "pipeline_run", "id": str(active)},
        )
    version_id = (
        await session.execute(
            select(PipelineVersion.id).where(
                PipelineVersion.pipeline_id == pipeline.id,
                PipelineVersion.version_number == pipeline.version,
            )
        )
    ).scalar_one()

    run_id = uuid.uuid4()
    job = await queue.enqueue(
        session,
        owner_id=user.id,
        kind=RUN_KIND,
        payload={"run_id": str(run_id), "project_id": str(project.id)},
        max_attempts=1,  # a crash never spends again on its own: the user resumes
        commit=False,
    )
    run = PipelineRun(
        id=run_id,
        owner_id=user.id,
        pipeline_id=pipeline.id,
        pipeline_version_id=version_id,
        project_id=project.id,
        job_id=job.id,
        input={"query": query},
        node_states={n.id: NodeState(type=n.type).as_dict() for n in graph.nodes},
    )
    session.add(run)
    await session.flush()
    session.add(_log(run, "Pipeline run queued", job_id=str(job.id)))
    pipeline.status = "running"
    await session.commit()
    return run


# -- the job --------------------------------------------------------------------------------------


def _node_labels(graph: PipelineGraph) -> dict[str, str]:
    """A name per node for progress messages; the id is added where two would read the same."""
    names = dict(NODE_TYPES)
    labels = {n.id: n.label or names[n.type] for n in graph.nodes}
    shared = list(labels.values())
    return {
        node_id: f"{label} [{node_id}]" if shared.count(label) > 1 else label
        for node_id, label in labels.items()
    }


class DbRunStore:
    """The `RunStore` of a `pipeline.run` job: one transaction per change, under the lease, so a
    claimant that lost it writes nothing."""

    def __init__(
        self,
        job: JobContext,
        run: PipelineRun,
        graph: PipelineGraph,
        states: Mapping[str, str] | None = None,
    ) -> None:
        self.job = job
        self.run = run
        self.labels = _node_labels(graph)
        self.seen: dict[str, str] = dict(states or {})  # node id -> status already logged

    async def save(
        self,
        states: Mapping[str, NodeState],
        node_id: str,
        checkpoint: dict[str, Any] | None,
    ) -> None:
        changed = {i: s for i, s in states.items() if self.seen.get(i, "pending") != s.status}
        values: dict[str, Any] = {"node_states": {i: s.as_dict() for i, s in states.items()}}
        if checkpoint is not None:
            patch = literal({node_id: checkpoint}, JSONB)
            values["checkpoints"] = PipelineRun.checkpoints.op("||", return_type=JSONB)(patch)
        async with self.job.sessionmaker() as session:
            if not await queue.lock_lease(session, self.job.job_id, self.job.lease):
                raise JobCancelledError(str(self.job.job_id))
            await session.execute(
                update(PipelineRun).where(PipelineRun.id == self.run.id).values(**values)
            )
            for changed_id, state in changed.items():
                session.add(self._node_log(changed_id, state))
            await session.commit()
        self.seen.update({i: s.status for i, s in changed.items()})

        ended = sum(s.status in ENDED for s in states.values())
        status = states[node_id].status
        word = "done" if status == "completed" else status
        await self.job.set_progress(
            min(99, 100 * ended // len(states)),
            f"{self.labels[node_id]}: {word} ({ended}/{len(states)})",
        )

    def _node_log(self, node_id: str, state: NodeState) -> ExecutionLog:
        message = {"running": "Node started"}.get(state.status, f"Node {state.status}")
        details: dict[str, Any] = {}
        if state.ms is not None:
            details["ms"] = state.ms
        if state.error is not None:
            details["code"] = state.error["code"]
        if state.blocked_by is not None:
            details["blocked_by"] = state.blocked_by
        level = {"failed": "error", "skipped": "warning"}.get(state.status, "info")
        return _log(
            self.run, message, level=level, node_id=node_id, node_type=state.type, **details
        )


def run_output(
    states: Mapping[str, Mapping[str, Any]], order: Sequence[str] | None = None
) -> dict[str, Any]:
    """`pipeline_runs.output` from stored node states: the answers, in `order`, and the total
    cost, which is None as soon as one part of it is unknown."""
    answers = []
    for node_id in order if order is not None else sorted(states):
        state = states[node_id]
        if state["type"] != "generator" or state["status"] != "completed":
            continue
        out = state["output"]
        answers.append(
            {
                "node_id": node_id,
                **{k: out[k] for k in ("status", "text", "citations", "provider", "model")},
            }
        )
    costs = [state["cost_usd"] for state in states.values()]
    total = None if any(c is None for c in costs) else sum(costs)
    return {"answers": answers, "total_cost_usd": total}


async def _finish(
    ctx: JobContext, run: PipelineRun, status: str, error: str | None, output: dict[str, Any] | None
) -> None:
    async with ctx.sessionmaker() as session:
        if not await queue.lock_lease(session, ctx.job_id, ctx.lease):
            raise JobCancelledError(str(ctx.job_id))
        await session.execute(
            update(PipelineRun)
            .where(PipelineRun.id == run.id)
            .values(status=status, error=error, output=output, completed_at=_now())
        )
        await session.execute(_set_pipeline_status(run, status))
        level = "info" if status == "completed" else "error"
        session.add(_log(run, f"Pipeline run {status}", level=level))
        await session.commit()
    logger.info("pipeline run ended", extra={"run_id": str(run.id), "status": status})


@register(RUN_KIND)
async def run_pipeline(ctx: JobContext) -> dict[str, Any] | None:
    """Payload `{run_id, project_id}`. Result `{run_id, status}`; a run with a failed node raises,
    so its job is `failed` too. A cancelled or lost job writes nothing here: the queue's hook, or
    the next claimant, owns the run."""
    run_id = uuid.UUID(str(ctx.payload["run_id"]))
    project_id = uuid.UUID(str(ctx.payload["project_id"]))
    async with ctx.sessionmaker() as session:
        if not await queue.lock_lease(session, ctx.job_id, ctx.lease):
            raise JobCancelledError(str(ctx.job_id))
        run = await session.get(PipelineRun, run_id)
        if run is None or run.status not in ACTIVE_RUN_STATUSES:
            return {"run_id": str(run_id), "status": "missing" if run is None else run.status}
        version = await session.get_one(PipelineVersion, run.pipeline_version_id)
        run.status = "running"
        run.started_at = run.started_at or _now()
        await session.commit()
    graph = PipelineGraph.model_validate(version.config)

    async def execute(node: Node, run_context: RunContext) -> Any:
        return await nodes.execute(node, run_context, ctx)

    states = await run_graph(
        graph,
        RunContext(
            query=run.input.get("query"), project_id=project_id, owner_id=ctx.owner_id, graph=graph
        ),
        execute,
        DbRunStore(ctx, run, graph),
        check=ctx.raise_if_cancelled,
        poll_seconds=ctx.settings.job_poll_interval_seconds,
    )

    order = [n.id for n in graph.nodes]
    failed = [i for i in order if states[i].status == "failed"]
    error = None
    if failed:
        first = states[failed[0]].error or {}
        error = f"{len(failed)} node(s) failed; first: {failed[0]} ({first.get('code')})"
    status = "failed" if failed else "completed"
    output = run_output({i: s.as_dict() for i, s in states.items()}, order)
    await _finish(ctx, run, status, error, output)
    if error is not None:
        raise AppError(ErrorCode.INTERNAL_ERROR, error, details={"reason": "run_failed"})
    return {"run_id": str(run_id), "status": status}


@queue.on_abandoned(RUN_KIND)
async def _settle_run(
    session: AsyncSession, job_id: uuid.UUID, payload: dict[str, Any], reason: str
) -> None:
    """The job ended without the handler: no run and no node may stay `running`. Completed nodes
    and checkpoints stay, so the run can be resumed."""
    try:
        run_id = uuid.UUID(str(payload["run_id"]))
    except (KeyError, ValueError):
        return
    run = (
        await session.execute(
            select(PipelineRun)
            .where(PipelineRun.id == run_id, PipelineRun.status.in_(ACTIVE_RUN_STATUSES))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if run is None:
        return
    states: dict[str, dict[str, Any]] = {}
    for node_id, stored in run.node_states.items():
        state = dict(stored)
        if state["status"] == "running":
            state.update(
                status="failed",
                error={"code": "interrupted", "message": INTERRUPTED},
                cost_usd=None,  # it may have paid for a call
            )
        elif state["status"] == "pending":
            state["status"] = "skipped"
        states[node_id] = state
    status = "cancelled" if reason == "cancelled" else "failed"
    run.node_states = states
    run.status = status
    run.error = "Cancelled" if reason == "cancelled" else INTERRUPTED
    run.output = run_output(states)
    run.completed_at = _now()
    await session.execute(_set_pipeline_status(run, "failed"))
    session.add(_log(run, f"Pipeline run {status}", level="warning", reason=reason))


# -- reading runs ---------------------------------------------------------------------------------


def _summary(run: PipelineRun, version: int) -> dict[str, Any]:
    return {
        **{
            key: getattr(run, key)
            for key in (
                "id",
                "pipeline_id",
                "project_id",
                "job_id",
                "mode",
                "target_node_id",
                "status",
                "error",
                "resumes",
                "created_at",
                "started_at",
                "completed_at",
            )
        },
        "version": version,
        "query": run.input.get("query"),
        "total_cost_usd": (run.output or {}).get("total_cost_usd"),
    }


def _runs(pipeline: Pipeline) -> Any:
    return (
        select(PipelineRun, PipelineVersion.version_number)
        .join(PipelineVersion, PipelineVersion.id == PipelineRun.pipeline_version_id)
        .where(PipelineRun.pipeline_id == pipeline.id, PipelineRun.owner_id == pipeline.owner_id)
    )


async def list_runs(
    session: AsyncSession, pipeline: Pipeline, page: int, per_page: int
) -> tuple[list[PipelineRunSummaryOut], int]:
    """(one page of the pipeline's runs, newest first; how many there are)."""
    total = (
        await session.execute(
            select(func.count())
            .select_from(PipelineRun)
            .where(PipelineRun.pipeline_id == pipeline.id)
        )
    ).scalar_one()
    rows = await session.execute(
        _runs(pipeline)
        .order_by(PipelineRun.created_at.desc(), PipelineRun.id)
        .limit(per_page)
        .offset((page - 1) * per_page)
    )
    return [PipelineRunSummaryOut.model_validate(_summary(*row)) for row in rows], total


async def get_run(session: AsyncSession, pipeline: Pipeline, run_id: uuid.UUID) -> PipelineRunOut:
    """The run with its node states and last logs; 404 unless it is this pipeline's."""
    row = (await session.execute(_runs(pipeline).where(PipelineRun.id == run_id))).first()
    if row is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "Run not found",
            details={"resource": "pipeline_run", "id": str(run_id)},
        )
    run, version = row
    logs = (
        await session.execute(
            select(ExecutionLog)
            .where(ExecutionLog.run_id == run.id)
            .order_by(ExecutionLog.created_at.desc(), ExecutionLog.id)
            .limit(MAX_LOGS)
        )
    ).scalars()
    return PipelineRunOut.model_validate(
        {
            **_summary(run, version),
            "node_states": run.node_states,
            "output": run.output,
            "logs": [RunLogOut.model_validate(entry) for entry in reversed(logs.all())],
        }
    )
