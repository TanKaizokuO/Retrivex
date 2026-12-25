"""Pipeline runs: queueing, resuming, the `pipeline.run` and `pipeline.execute` jobs, and reading
runs back (F-PRJ-07..09, F-PIP-01, F-PIP-09).

A run executes the graph of one stored pipeline version, all of it (`full`) or one node with its
ancestors (`node`). Its row holds the state of every node, written after each change under the
job's lease, and the checkpoints a resume starts from. The run never stays `running`: the handler
ends it, or the queue's hook does when the job ends without the handler (cancelled, or its worker
stopped). A resume gives the same row a new job; only that job may write it from then on. A
`node` run never changes the status of its pipeline: it says nothing of the whole graph.

`pipeline.execute` runs a graph that is not stored: it lives in the job payload, and the job's
result is all that is left of it.

Lock order: job, run, pipeline. `start_run` takes project, then pipeline; `resume_run` takes
project, then run, then pipeline; neither takes a job row. Execution logs and the application log
hold ids, codes, counts and timings, never the query, chunk text or answers.
"""

import logging
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, literal, select, text, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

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
from retrivex.pipeline.runner import (
    ENDED,
    Execute,
    NodeResult,
    NodeState,
    RunContext,
    run_graph,
)
from retrivex.pipeline.schema import (
    ChunkerNode,
    Node,
    PipelineGraph,
    SourceNode,
)
from retrivex.pipeline.validate import ValidationReport
from retrivex.recommend.vocabulary import NODE_TYPES
from retrivex.schemas.pipelines import (
    PipelineExecuteRequest,
    PipelineRunOut,
    PipelineRunRequest,
    PipelineRunSummaryOut,
    RunLogOut,
)
from retrivex.services import call_estimates, index_guard, pipeline_store
from retrivex.usage import UsageLedger

logger = logging.getLogger(__name__)

RUN_KIND = index_guard.PIPELINE_RUN_KIND
EXECUTE_KIND = index_guard.PIPELINE_EXECUTE_KIND
ACTIVE_RUN_STATUSES = ("pending", "running")
RESUMABLE_STATUSES = ("failed", "cancelled")
# node types that read the query; a single step that runs none of them needs none
QUERY_NODE_TYPES = frozenset({"retriever", "reranker", "generator"})
CHANGED_SINCE = "Documents or chunks changed since the last attempt: nothing is reused"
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
    session: AsyncSession,
    user_id: uuid.UUID,
    project_id: uuid.UUID,
    graph: PipelineGraph,
    document_ids: Sequence[uuid.UUID] | None = None,
) -> list[call_estimates.DocumentFacts]:
    """What the estimate needs to know of the documents the source node selects, or of
    `document_ids`, those a resumed run selected before."""
    source = next(n for n in graph.nodes if isinstance(n, SourceNode))
    stmt = select(Document.id, func.char_length(func.coalesce(Document.extracted_text, ""))).where(
        Document.project_id == project_id,
        Document.owner_id == user_id,
        Document.status == "ready",
    )
    if document_ids is not None:
        stmt = stmt.where(Document.id.in_(document_ids))
    elif source.config.mode == "documents":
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


def _ancestry(graph: PipelineGraph, node_id: str) -> set[str]:
    """`node_id` and every node upstream of it (a valid graph gives a node one input)."""
    parent = {e.target: e.source for e in graph.edges}
    found = {node_id}
    while node_id in parent and parent[node_id] not in found:
        node_id = parent[node_id]
        found.add(node_id)
    return found


def _runnable(
    report: ValidationReport, project: Project | None, raw: Mapping[str, Any]
) -> tuple[Project, PipelineGraph]:
    """The project and graph to run, or 400 `invalid_pipeline` with the report's errors."""
    if not report.valid or project is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "The pipeline cannot run",
            details={"reason": "invalid_pipeline", "errors": report.as_dict()["errors"]},
        )
    return project, PipelineGraph.model_validate(raw)


def _query_for(
    graph: PipelineGraph, scope: Collection[str] | None, query: str | None
) -> str | None:
    """The stripped query, or None; 400 `query_required` when a node to run reads it."""
    query = (query or "").strip() or None
    reads = any(
        n.type in QUERY_NODE_TYPES and (scope is None or n.id in scope) for n in graph.nodes
    )
    if query is None and reads:
        raise AppError(
            ErrorCode.BAD_REQUEST, "A query is needed", details={"reason": "query_required"}
        )
    return query


async def _require_no_active_run(session: AsyncSession, pipeline_id: uuid.UUID) -> None:
    """409 `run_active`. The caller holds the pipeline's row lock."""
    active = (
        await session.execute(
            select(PipelineRun.id)
            .where(
                PipelineRun.pipeline_id == pipeline_id,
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


async def _enqueue(
    session: AsyncSession, user: User, kind: str, payload: dict[str, Any]
) -> uuid.UUID:
    """Add the job to the caller's transaction."""
    job = await queue.enqueue(
        session,
        owner_id=user.id,
        kind=kind,
        payload=payload,
        max_attempts=1,  # a crash never spends again on its own: the user resumes
        commit=False,
    )
    return job.id


async def start_run(
    session: AsyncSession,
    settings: Settings,
    ledger: UsageLedger,
    user: User,
    pipeline: Pipeline,
    body: PipelineRunRequest,
    *,
    node_id: str | None = None,
) -> PipelineRun:
    """Queue a run of the pipeline's current version, or with `node_id` of that node and its
    ancestors; the run and its job commit together.

    404 for a project that is not the caller's or an unknown node, 400 `invalid_pipeline` (the
    whole graph must be valid) or `query_required`, the cap's errors when the estimate cannot fit
    today, 409 `index_busy`, `version_changed` (`body.expected_version` is not the pipeline's) or
    `run_active`.
    """
    project: Project | None = None
    project_id = body.project_id or pipeline.project_id
    if project_id is not None:
        project = await pipeline_store.check_project(session, user, project_id)
        # Project first, then pipeline: from here to the commit neither can change under us.
        await index_guard.require_idle_index(session, project.id)
    pipeline = await pipeline_store.get_pipeline(session, user, pipeline.id, lock=True)
    await session.refresh(pipeline)
    pipeline_store.require_version(pipeline, body.expected_version)

    raw = {key: getattr(pipeline, key) for key in pipeline_store.GRAPH_KEYS}
    if node_id is not None and node_id not in [n.get("id") for n in pipeline.nodes]:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "Node not found",
            details={"resource": "pipeline_node", "id": node_id},
        )
    report = await pipeline_store.validate(session, settings, user, raw, project_id, for_run=True)
    project, graph = _runnable(report, project, raw)
    scope = None if node_id is None else _ancestry(graph, node_id)
    query = _query_for(graph, scope, body.query)
    facts = await document_facts(session, user.id, project.id, graph)
    calls = call_estimates.pipeline_calls(settings, project, graph, facts, scope)
    await ledger.require(user.id, calls)

    await _require_no_active_run(session, pipeline.id)
    version_id = (
        await session.execute(
            select(PipelineVersion.id).where(
                PipelineVersion.pipeline_id == pipeline.id,
                PipelineVersion.version_number == pipeline.version,
            )
        )
    ).scalar_one()

    run_id = uuid.uuid4()
    payload = {"run_id": str(run_id), "project_id": str(project.id)}
    job_id = await _enqueue(session, user, RUN_KIND, payload)
    run = PipelineRun(
        id=run_id,
        owner_id=user.id,
        pipeline_id=pipeline.id,
        pipeline_version_id=version_id,
        project_id=project.id,
        job_id=job_id,
        mode="full" if node_id is None else "node",
        target_node_id=node_id,
        input={"query": query},
        node_states={
            n.id: NodeState(type=n.type).as_dict()
            for n in graph.nodes
            if scope is None or n.id in scope
        },
    )
    session.add(run)
    await session.flush()
    session.add(_log(run, "Pipeline run queued", job_id=str(job_id)))
    if node_id is None:
        pipeline.status = "running"
    await session.commit()
    return run


# -- resume ---------------------------------------------------------------------------------------


def _add_costs(earlier: float | None, states: Iterable[Mapping[str, Any]]) -> float | None:
    """`earlier` plus the cost of these node states; None (unknown) as soon as one part is."""
    costs = [earlier, *(state["cost_usd"] for state in states)]
    return None if any(c is None for c in costs) else sum(c for c in costs if c is not None)


def _earlier_cost(run: PipelineRun) -> float | None:
    """What the attempts before this one spent on work that is no longer in `node_states`."""
    cost: float | None = run.input.get("earlier_cost_usd", 0.0)
    return cost


async def _sources_changed(
    session: AsyncSession, run: PipelineRun, graph: PipelineGraph, done: Collection[str]
) -> bool:
    """Whether what the completed nodes were computed from is gone: a selected document is no
    longer ready, or the chunk ids differ from the chunker's fingerprint."""
    source = next(n for n in graph.nodes if isinstance(n, SourceNode))
    if source.id not in done or run.project_id is None:
        return False
    ids = nodes.load_value("source", run.checkpoints[source.id])
    ready = (
        await session.execute(
            select(func.count())
            .select_from(Document)
            .where(
                Document.id.in_(ids),
                Document.project_id == run.project_id,
                Document.owner_id == run.owner_id,
                Document.status == "ready",
            )
        )
    ).scalar_one()
    if ready != len(ids):
        return True
    chunker = next(n for n in graph.nodes if isinstance(n, ChunkerNode))
    if chunker.id not in done:
        return False
    fingerprint = await nodes.index_fingerprint(session, run.project_id, ids)
    return bool(fingerprint != run.checkpoints[chunker.id]["value"])


async def _reusable(
    session: AsyncSession, run: PipelineRun, graph: PipelineGraph
) -> tuple[dict[str, NodeState], bool]:
    """(the completed nodes a new attempt keeps, marked `reused`; whether it keeps none because
    the documents or chunks changed). `run.checkpoints` must be loaded."""
    done = {
        node_id: NodeState(**{**state, "reused": True})
        for node_id, state in run.node_states.items()
        if state["status"] == "completed" and node_id in run.checkpoints
    }
    parent = {e.target: e.source for e in graph.edges}
    while orphans := [i for i in done if i in parent and parent[i] not in done]:
        for node_id in orphans:
            del done[node_id]
    if done and await _sources_changed(session, run, graph, done):
        return {}, True
    return done, False


def _reset(run: PipelineRun, done: Mapping[str, NodeState]) -> None:
    """Every node not in `done` is `pending` again and loses its checkpoint. What those nodes
    spent, or may have spent, stays in the run's total."""
    dropped = [state for node_id, state in run.node_states.items() if node_id not in done]
    run.input = {**run.input, "earlier_cost_usd": _add_costs(_earlier_cost(run), dropped)}
    run.node_states = {
        node_id: (done[node_id] if node_id in done else NodeState(type=state["type"])).as_dict()
        for node_id, state in run.node_states.items()
    }
    run.checkpoints = {i: c for i, c in run.checkpoints.items() if i in done}


def _log_changed(session: AsyncSession, run: PipelineRun) -> None:
    session.add(_log(run, CHANGED_SINCE, level="warning"))
    logger.warning(CHANGED_SINCE, extra={"run_id": str(run.id)})


async def _own_run(
    session: AsyncSession, pipeline: Pipeline, run_id: uuid.UUID, *, lock: bool = False
) -> PipelineRun:
    """This pipeline's run, or 404. `lock` also loads the checkpoints."""
    stmt = select(PipelineRun).where(
        PipelineRun.id == run_id,
        PipelineRun.pipeline_id == pipeline.id,
        PipelineRun.owner_id == pipeline.owner_id,
    )
    if lock:
        stmt = (
            stmt.options(undefer(PipelineRun.checkpoints))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    run = (await session.execute(stmt)).scalar_one_or_none()
    if run is None:
        raise _run_not_found(run_id)
    return run


def _require_resumable(run: PipelineRun) -> None:
    if run.status not in RESUMABLE_STATUSES:
        raise AppError(
            ErrorCode.ALREADY_EXISTS,
            "Only a failed or cancelled run can be resumed",
            details={"reason": "run_not_resumable", "status": run.status},
        )


async def resume_run(
    session: AsyncSession,
    settings: Settings,
    ledger: UsageLedger,
    user: User,
    pipeline: Pipeline,
    run_id: uuid.UUID,
) -> PipelineRun:
    """Queue another attempt at a failed or cancelled run, with the graph of the run's version.
    Completed nodes are reused unless the documents or chunks changed; the rest run again.

    404 for a run that is not this pipeline's, 409 `run_not_resumable`, `index_busy` or
    `run_active`, 400 `invalid_pipeline` when the version can no longer run, the cap's errors when
    what is left cannot fit today.
    """
    run = await _own_run(session, pipeline, run_id)
    _require_resumable(run)
    project: Project | None = None
    if run.project_id is not None:
        project = await pipeline_store.check_project(session, user, run.project_id)
        await index_guard.require_idle_index(session, project.id)
    run = await _own_run(session, pipeline, run_id, lock=True)
    _require_resumable(run)  # another resume may have come first
    pipeline = await pipeline_store.get_pipeline(session, user, pipeline.id, lock=True)
    await session.refresh(pipeline)

    version = await session.get_one(PipelineVersion, run.pipeline_version_id)
    report = await pipeline_store.validate(
        session, settings, user, version.config, run.project_id, for_run=True
    )
    project, graph = _runnable(report, project, version.config)
    await _require_no_active_run(session, pipeline.id)

    done, changed = await _reusable(session, run, graph)
    remaining = [node_id for node_id in run.node_states if node_id not in done]
    source = next(n for n in graph.nodes if isinstance(n, SourceNode))
    selected = nodes.load_value("source", run.checkpoints[source.id]) if source.id in done else None
    facts = await document_facts(session, user.id, project.id, graph, selected)
    calls = call_estimates.pipeline_calls(settings, project, graph, facts, remaining)
    await ledger.require(user.id, calls)

    payload = {"run_id": str(run.id), "project_id": str(project.id)}
    job_id = await _enqueue(session, user, RUN_KIND, payload)
    _reset(run, done)
    run.job_id = job_id
    run.status = "pending"
    run.error = run.output = None
    run.started_at = run.completed_at = None
    run.resumes += 1
    if changed:
        _log_changed(session, run)
    session.add(
        _log(
            run,
            "Pipeline run resumed",
            job_id=str(job_id),
            reused=len(done),
            to_run=len(remaining),
        )
    )
    # An older version's run says nothing of the pipeline as it is now.
    if run.mode == "full" and version.version_number == pipeline.version:
        pipeline.status = "running"
    await session.commit()
    return run


# -- the stateless execute ------------------------------------------------------------------------


async def queue_execute(
    session: AsyncSession,
    settings: Settings,
    ledger: UsageLedger,
    user: User,
    body: PipelineExecuteRequest,
) -> uuid.UUID:
    """Queue `pipeline.execute` for a graph that is not stored; returns the job id. Refused as
    `start_run` would refuse it. No pipeline or run row is written."""
    project: Project | None = None
    if body.project_id is not None:
        project = await pipeline_store.check_project(session, user, body.project_id)
        await index_guard.require_idle_index(session, project.id)
    raw = {"nodes": body.nodes, "edges": body.edges}
    report = await pipeline_store.validate(
        session, settings, user, raw, body.project_id, for_run=True
    )
    project, graph = _runnable(report, project, raw)
    query = _query_for(graph, None, body.config.query)
    facts = await document_facts(session, user.id, project.id, graph)
    await ledger.require(user.id, call_estimates.pipeline_calls(settings, project, graph, facts))
    job_id = await _enqueue(
        session,
        user,
        EXECUTE_KIND,
        {"project_id": str(project.id), "query": query, "graph": graph.model_dump(mode="json")},
    )
    await session.commit()
    return job_id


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


async def _report_progress(
    job: JobContext, labels: Mapping[str, str], states: Mapping[str, NodeState], node_id: str
) -> None:
    ended = sum(s.status in ENDED for s in states.values())
    status = states[node_id].status
    word = "done" if status == "completed" else status
    await job.set_progress(
        min(99, 100 * ended // len(states)),
        f"{labels[node_id]}: {word} ({ended}/{len(states)})",
    )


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
        await _report_progress(self.job, self.labels, states, node_id)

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


def _fallback_notes(node_id: str, state: Mapping[str, Any]) -> list[str]:
    """What a completed node says it did less well than configured. A generator speaks for
    itself in its answer."""
    output = state.get("output") or {}
    status = output.get("status")
    if state["type"] == "generator" or state["status"] != "completed":
        return []
    if status not in ("partial", "degraded"):
        return []
    return [f"{node_id}: {note}" for note in output.get("notes") or [f"it reports {status}"]]


def run_output(
    states: Mapping[str, Mapping[str, Any]],
    parent: Mapping[str, str],
    order: Sequence[str] | None = None,
    earlier_cost: float | None = 0.0,
) -> dict[str, Any]:
    """`pipeline_runs.output` from stored node states: the answers, in `order`, and the total
    cost with `earlier_cost`, which is None as soon as one part of it is unknown. An answer is
    `partial` when a node upstream of it (`parent`: node id -> its input) fell back, and the run
    is when any node did."""
    order = order if order is not None else sorted(states)
    fallbacks = {i: _fallback_notes(i, states[i]) for i in order}
    answers = []
    for node_id in order:
        state = states[node_id]
        if state["type"] != "generator" or state["status"] != "completed":
            continue
        out = state["output"]
        upstream, above = set(), parent.get(node_id)
        while above is not None and above not in upstream:
            upstream.add(above)
            above = parent.get(above)
        notes = [note for i in order if i in upstream for note in fallbacks[i]]
        answers.append(
            {
                "node_id": node_id,
                **{k: out[k] for k in ("status", "text", "citations", "provider", "model")},
                "notes": notes,
            }
        )
        if notes and out["status"] == "ok":
            answers[-1]["status"] = "partial"
    every = [note for i in order for note in fallbacks[i]]
    return {
        "answers": answers,
        "status": "partial" if every else "ok",
        "notes": every,
        "total_cost_usd": _add_costs(earlier_cost, states.values()),
    }


async def _finish(
    ctx: JobContext, run: PipelineRun, status: str, error: str | None, output: dict[str, Any] | None
) -> None:
    values: dict[str, Any] = {"status": status, "error": error, "output": output}
    if status == "completed":
        values["checkpoints"] = {}  # they hold chunk text, and only a resume reads them
    async with ctx.sessionmaker() as session:
        if not await queue.lock_lease(session, ctx.job_id, ctx.lease):
            raise JobCancelledError(str(ctx.job_id))
        await session.execute(
            update(PipelineRun)
            .where(PipelineRun.id == run.id)
            .values(**values, completed_at=_now())
        )
        if run.mode == "full":
            await session.execute(_set_pipeline_status(run, status))
        level = "info" if status == "completed" else "error"
        session.add(_log(run, f"Pipeline run {status}", level=level))
        await session.commit()
    logger.info("pipeline run ended", extra={"run_id": str(run.id), "status": status})


def _executor(job: JobContext) -> Execute:
    async def execute(node: Node, run_context: RunContext) -> NodeResult:
        return await nodes.execute(node, run_context, job)

    return execute


def _failure(states: Mapping[str, NodeState], order: Sequence[str]) -> str | None:
    failed = [i for i in order if states[i].status == "failed"]
    if not failed:
        return None
    first = states[failed[0]].error or {}
    return f"{len(failed)} node(s) failed; first: {failed[0]} ({first.get('code')})"


@register(RUN_KIND)
async def run_pipeline(ctx: JobContext) -> dict[str, Any] | None:
    """Payload `{run_id, project_id}`. Result `{run_id, status}`; a run with a failed node raises,
    so its job is `failed` too. A cancelled or lost job writes nothing here: the queue's hook, or
    the next claimant, owns the run. Nodes already `completed` on the row are not run again."""
    run_id = uuid.UUID(str(ctx.payload["run_id"]))
    project_id = uuid.UUID(str(ctx.payload["project_id"]))
    async with ctx.sessionmaker() as session:
        if not await queue.lock_lease(session, ctx.job_id, ctx.lease):
            raise JobCancelledError(str(ctx.job_id))
        run = await session.get(
            PipelineRun,
            run_id,
            options=[undefer(PipelineRun.checkpoints)],
            with_for_update=True,
        )
        if run is None or run.status not in ACTIVE_RUN_STATUSES:
            return {"run_id": str(run_id), "status": "missing" if run is None else run.status}
        if run.job_id != ctx.job_id:  # resumed since: another job's run now
            return {"run_id": str(run_id), "status": "superseded"}
        version = await session.get_one(PipelineVersion, run.pipeline_version_id)
        graph = PipelineGraph.model_validate(version.config)
        # again: a document may have gone while the job was queued
        done, changed = await _reusable(session, run, graph)
        if changed:
            _reset(run, done)
            _log_changed(session, run)
        values = {
            node.id: nodes.load_value(node.type, run.checkpoints[node.id])
            for node in graph.nodes
            if node.id in done
        }
        run.status = "running"
        run.started_at = run.started_at or _now()
        await session.commit()

    states = await run_graph(
        graph,
        RunContext(
            query=run.input.get("query"),
            project_id=project_id,
            owner_id=ctx.owner_id,
            graph=graph,
            values=values,
        ),
        _executor(ctx),
        DbRunStore(ctx, run, graph, {node_id: "completed" for node_id in done}),
        only=None if run.target_node_id is None else _ancestry(graph, run.target_node_id),
        done=done,
        check=ctx.raise_if_cancelled,
        poll_seconds=ctx.settings.job_poll_interval_seconds,
    )

    order = [n.id for n in graph.nodes if n.id in states]
    error = _failure(states, order)
    status = "failed" if error else "completed"
    parent = {e.target: e.source for e in graph.edges}
    output = run_output(
        {i: s.as_dict() for i, s in states.items()}, parent, order, earlier_cost=_earlier_cost(run)
    )
    await _finish(ctx, run, status, error, output)
    if error is not None:
        raise AppError(ErrorCode.INTERNAL_ERROR, error, details={"reason": "run_failed"})
    return {"run_id": str(run_id), "status": status}


class MemoryRunStore:
    """The `RunStore` of a `pipeline.execute` job: the states stay in memory, so only the job's
    progress is written. A cancelled job starts no further node."""

    def __init__(self, job: JobContext, graph: PipelineGraph) -> None:
        self.job = job
        self.labels = _node_labels(graph)

    async def save(
        self,
        states: Mapping[str, NodeState],
        node_id: str,
        checkpoint: dict[str, Any] | None,
    ) -> None:
        await self.job.raise_if_cancelled()
        await _report_progress(self.job, self.labels, states, node_id)


@register(EXECUTE_KIND)
async def execute_pipeline(ctx: JobContext) -> dict[str, Any] | None:
    """Payload `{project_id, query, graph}`. Result `{status, results: {node_id: output},
    errors: {node_id: {code, message}}}`; the job completes even when a node failed, because
    `jobs.error` could not carry the results. A skipped node is in neither."""
    graph = PipelineGraph.model_validate(ctx.payload["graph"])
    states = await run_graph(
        graph,
        RunContext(
            query=ctx.payload["query"],
            project_id=uuid.UUID(str(ctx.payload["project_id"])),
            owner_id=ctx.owner_id,
            graph=graph,
        ),
        _executor(ctx),
        MemoryRunStore(ctx, graph),
        check=ctx.raise_if_cancelled,
        poll_seconds=ctx.settings.job_poll_interval_seconds,
    )
    errors = {i: s.error for i, s in states.items() if s.status == "failed"}
    return {
        "status": "failed" if errors else "success",
        "results": {i: s.output for i, s in states.items() if s.status == "completed"},
        "errors": errors,
    }


@queue.on_abandoned(RUN_KIND)
async def _settle_run(
    session: AsyncSession, job_id: uuid.UUID, payload: dict[str, Any], reason: str
) -> None:
    """The job ended without the handler: no run and no node may stay `running`. Completed nodes
    and checkpoints stay, so the run can be resumed. A run that has since been resumed belongs to
    another job and is left alone."""
    try:
        run_id = uuid.UUID(str(payload["run_id"]))
    except (KeyError, ValueError):
        return
    run = (
        await session.execute(
            select(PipelineRun)
            .where(
                PipelineRun.id == run_id,
                PipelineRun.job_id == job_id,
                PipelineRun.status.in_(ACTIVE_RUN_STATUSES),
            )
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
    version = await session.get_one(PipelineVersion, run.pipeline_version_id)
    parent = {e["target"]: e["source"] for e in version.config["edges"]}
    run.output = run_output(states, parent, earlier_cost=_earlier_cost(run))
    run.completed_at = _now()
    if run.mode == "full":
        await session.execute(_set_pipeline_status(run, "failed"))
    session.add(_log(run, f"Pipeline run {status}", level="warning", reason=reason))


# -- a deleted project ----------------------------------------------------------------------------

# Its runs stay, without the text of its documents: no checkpoint, no node output (they hold
# previews) and no answer or citation.
_FORGET_RUNS = text("""
    UPDATE pipeline_runs SET
        checkpoints = '{}'::jsonb,
        node_states = coalesce(
            (SELECT jsonb_object_agg(s.key, s.value || '{"output": null}'::jsonb)
             FROM jsonb_each(node_states) AS s),
            '{}'::jsonb),
        output = CASE WHEN jsonb_typeof(output -> 'answers') = 'array' THEN jsonb_set(
            output, '{answers}', coalesce(
                (SELECT jsonb_agg(a.value || '{"text": "", "citations": []}'::jsonb ORDER BY a.n)
                 FROM jsonb_array_elements(output -> 'answers') WITH ORDINALITY AS a(value, n)),
                '[]'::jsonb))
            ELSE output END
    WHERE project_id = :project
""")
_FORGET_RESULTS = text(
    "UPDATE jobs SET result = NULL WHERE kind = :kind AND payload ->> 'project_id' = :project"
)


async def forget_project_text(session: AsyncSession, project_id: uuid.UUID) -> None:
    """Remove document text from the pipeline runs and `pipeline.execute` results of a project
    that is being deleted. Call after its jobs are cancelled; does not commit."""
    await session.execute(_FORGET_RUNS, {"project": project_id})
    await session.execute(_FORGET_RESULTS, {"kind": EXECUTE_KIND, "project": str(project_id)})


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


def _run_not_found(run_id: uuid.UUID) -> AppError:
    return AppError(
        ErrorCode.NOT_FOUND,
        "Run not found",
        details={"resource": "pipeline_run", "id": str(run_id)},
    )


async def get_run(session: AsyncSession, pipeline: Pipeline, run_id: uuid.UUID) -> PipelineRunOut:
    """The run with its node states and last logs; 404 unless it is this pipeline's."""
    row = (await session.execute(_runs(pipeline).where(PipelineRun.id == run_id))).first()
    if row is None:
        raise _run_not_found(run_id)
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
