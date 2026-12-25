"""Stored pipelines: create, update, delete and validation against the database (F-PRJ-06).

The graph is checked by `pipeline.validate`, which knows no database; `validate` adds what only the
database knows. P25 calls it with `for_run=True` before it runs a pipeline.
"""

import contextlib
import json
import uuid
from collections.abc import Mapping
from typing import Any

import anyio
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.auth.deps import owned_or_404
from retrivex.config import Settings
from retrivex.cost.estimate import Volume
from retrivex.db.models.chunk import Chunk
from retrivex.db.models.document import Document
from retrivex.db.models.job import TERMINAL_STATUSES, Job
from retrivex.db.models.pipeline import Pipeline, PipelineRun, PipelineVersion
from retrivex.db.models.project import Project
from retrivex.db.models.user import User
from retrivex.errors import AppError, ErrorCode
from retrivex.jobs import queue
from retrivex.pipeline.limits import oversize_graph
from retrivex.pipeline.schema import (
    ChunkerNode,
    EmbedderNode,
    PipelineGraph,
    PipelineSettings,
    SourceNode,
    children_of,
)
from retrivex.pipeline.validate import ValidationReport, parse_graph, validate_graph
from retrivex.providers.embeddings import catalogue
from retrivex.providers.errors import ProviderUnavailable
from retrivex.providers.llm.base import LLM, get_llm
from retrivex.recommend import vocabulary
from retrivex.services import chunking_service

GRAPH_KEYS = ("nodes", "edges", "settings")


async def check_project(session: AsyncSession, user: User, project_id: uuid.UUID) -> Project:
    """The caller's project; 404 for an unknown or foreign id."""
    return await owned_or_404(session, Project, project_id, user, resource="project")


def _not_found(pipeline_id: uuid.UUID) -> AppError:
    return AppError(
        ErrorCode.NOT_FOUND,
        "Pipeline not found",
        details={"resource": "pipeline", "id": str(pipeline_id)},
    )


async def require_pipeline(session: AsyncSession, user: User, pipeline_id: uuid.UUID) -> None:
    """404 unless the pipeline is the caller's. The graph is not loaded."""
    stmt = select(Pipeline.id).where(Pipeline.id == pipeline_id, Pipeline.owner_id == user.id)
    if (await session.execute(stmt)).scalar_one_or_none() is None:
        raise _not_found(pipeline_id)


async def get_pipeline(
    session: AsyncSession, user: User, pipeline_id: uuid.UUID, *, lock: bool = False
) -> Pipeline:
    """The caller's pipeline, or 404. `lock` keeps its row locked until the transaction ends."""
    stmt = select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.owner_id == user.id)
    if lock:
        stmt = stmt.with_for_update()
    pipeline = (await session.execute(stmt)).scalar_one_or_none()
    if pipeline is None:
        raise _not_found(pipeline_id)
    return pipeline


def require_version(pipeline: Pipeline, expected: int | None) -> None:
    """409 `version_changed` when `expected` is given and is not the stored version. The caller
    holds the pipeline's row lock, so the version cannot change before it commits."""
    if expected is not None and expected != pipeline.version:
        raise AppError(
            ErrorCode.ALREADY_EXISTS,
            "This pipeline was changed elsewhere",
            details={
                "reason": "version_changed",
                "resource": "pipeline",
                "id": str(pipeline.id),
                "current_version": pipeline.version,
            },
        )


def _config(graph: PipelineGraph) -> dict[str, Any]:
    return graph.model_dump(mode="json")


def _check_size(graph: Mapping[str, Any]) -> None:
    """422 for a graph above the size caps: one stored before them, or grown by its defaults."""
    found = oversize_graph(graph)
    if found is not None:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            found.message,
            details={"field": found.field, "limit": found.limit},
        )


def _canonical(graph: PipelineGraph) -> str:
    """For comparing graphs as JSON: in Python `1 == True == 1.0`, which would lose an edit."""
    return json.dumps(_config(graph), sort_keys=True)


def _add_version(session: AsyncSession, pipeline: Pipeline) -> None:
    config = {key: getattr(pipeline, key) for key in GRAPH_KEYS}
    session.add(
        PipelineVersion(pipeline_id=pipeline.id, version_number=pipeline.version, config=config)
    )


async def create(
    session: AsyncSession,
    user: User,
    *,
    name: str,
    graph: PipelineGraph,
    description: str | None = None,
    project_id: uuid.UUID | None = None,
    preset_id: uuid.UUID | None = None,
) -> Pipeline:
    """A `draft` at version 1. `preset_id` names the preset it was made from. Commits."""
    _check_size(_config(graph))
    if project_id is not None:
        await check_project(session, user, project_id)
    pipeline = Pipeline(
        id=uuid.uuid4(),
        owner_id=user.id,
        project_id=project_id,
        preset_id=preset_id,
        name=name,
        description=description,
        version=1,
        **_config(graph),
    )
    session.add(pipeline)
    await session.flush()  # the version row refers to it
    _add_version(session, pipeline)
    await session.commit()
    return pipeline


def _changed_graph(pipeline: Pipeline, changes: Mapping[str, Any]) -> PipelineGraph | None:
    """The graph and settings after `changes`, or None when they stay as they are."""
    if not any(key in changes for key in GRAPH_KEYS):
        return None
    stored = {key: getattr(pipeline, key) for key in GRAPH_KEYS}
    merged = {key: changes.get(key, stored[key]) for key in GRAPH_KEYS}
    _check_size(merged)
    old = None
    if oversize_graph(stored) is None:
        # one saved under older rules: whatever is sent replaces it
        with contextlib.suppress(ValidationError):
            old = PipelineGraph.model_validate(stored)
    try:
        new = PipelineGraph.model_validate(merged)
    except ValidationError:  # only the stored part can be at fault: the sent one is validated
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "The stored graph is not valid any more. Send nodes, edges and settings to replace it.",
        ) from None
    if old is not None and _canonical(old) == _canonical(new):
        return None
    return new


async def update(
    session: AsyncSession,
    user: User,
    pipeline_id: uuid.UUID,
    changes: Mapping[str, Any],
    *,
    expected_version: int | None = None,
) -> Pipeline:
    """Apply a partial update (`name`, `description`, `project_id`, `nodes`, `edges`, `settings`).
    A real change of the graph or settings is the next version and makes the pipeline a `draft`
    again. The row is locked first, so two updates cannot take the same version number, and
    `expected_version` is compared under that lock. Only the graph and settings raise the version:
    a change of name, description or project does not. Commits."""
    pipeline = await get_pipeline(session, user, pipeline_id, lock=True)
    require_version(pipeline, expected_version)
    if changes.get("project_id") is not None:
        await check_project(session, user, changes["project_id"])
    graph = _changed_graph(pipeline, changes)
    for key in ("name", "description", "project_id"):
        if key in changes:
            setattr(pipeline, key, changes[key])
    if graph is not None:
        for key, value in _config(graph).items():
            setattr(pipeline, key, value)
        pipeline.version += 1
        pipeline.status = "draft"
        _add_version(session, pipeline)
    await session.commit()
    return pipeline


async def delete(session: AsyncSession, pipeline: Pipeline) -> None:
    """Delete the pipeline with its versions, runs and logs; an active run's job is cancelled
    first. Commits."""
    jobs = (
        await session.execute(
            select(Job)
            .join(PipelineRun, PipelineRun.job_id == Job.id)
            .where(PipelineRun.pipeline_id == pipeline.id, Job.status.not_in(TERMINAL_STATUSES))
        )
    ).scalars()
    for job in jobs.all():
        await queue.cancel(session, job)
    # Run rows before the pipeline row, the order a resume locks them in: the cascade alone would
    # take them the other way round and could deadlock with it.
    await session.execute(
        select(PipelineRun.id).where(PipelineRun.pipeline_id == pipeline.id).with_for_update()
    )
    await session.delete(pipeline)
    await session.commit()


# -- validation -----------------------------------------------------------------------------------


async def validate(
    session: AsyncSession,
    settings: Settings,
    user: User,
    raw: Mapping[str, Any],
    project_id: uuid.UUID | None = None,
    for_run: bool = False,
) -> ValidationReport:
    """The report for `raw` (`{nodes, edges, settings?}`, read loosely) against the project: the
    pure checks of `pipeline.validate` plus its documents and chunks. Without a project, or without
    ready documents, is a warning, and an error `for_run`. 404 for a project that is not the
    caller's. No model is called."""
    _check_size(raw)
    project = None
    if project_id is not None:
        project = await check_project(session, user, project_id)
    graph, issues = await anyio.to_thread.run_sync(
        parse_graph, raw.get("nodes"), raw.get("edges"), raw.get("settings")
    )
    # A node with an unreadable config was replaced by the defaults: its values are not compared.
    unread = {i.node_id for i in issues if i.code in ("invalid_config", "invalid_node")}

    facts = ValidationReport()
    missing = facts.error if for_run else facts.warning
    doc_char_count = 0
    if project is None:
        missing("project_required", "choose a project: a pipeline runs on its documents")
    elif graph is not None:
        doc_char_count, selected = await _check_documents(
            session, user, project, graph, unread, facts, for_run
        )
        await _check_chunks(session, project, settings, graph, unread, selected, facts)

    queries = (graph.settings if graph else PipelineSettings()).queries_per_month

    def check() -> ValidationReport:  # builds registries and rerankers: off the event loop
        return validate_graph(
            graph,
            vocabulary.build(settings),
            settings,
            Volume(doc_char_count=doc_char_count, queries_per_month=queries),
            parse_issues=issues,
        )

    report = await anyio.to_thread.run_sync(check)
    report.errors.extend(facts.errors)
    report.warnings.extend(facts.warnings)
    return report


async def _check_documents(
    session: AsyncSession,
    user: User,
    project: Project,
    graph: PipelineGraph,
    unread: set[str | None],
    facts: ValidationReport,
    for_run: bool,
) -> tuple[int, list[uuid.UUID]]:
    """Check what the source nodes select; returns the characters of its ready documents and the
    ids of those with text (every ready document of the project for a graph that has no source
    yet)."""
    rows = (
        await session.execute(
            select(
                Document.id,
                Document.status,
                func.char_length(func.coalesce(Document.extracted_text, "")),
            ).where(Document.project_id == project.id, Document.owner_id == user.id)
        )
    ).all()
    known = {row[0] for row in rows}
    ready = {row[0]: row[2] for row in rows if row[1] == "ready"}
    missing = facts.error if for_run else facts.warning
    sources = [n for n in graph.nodes if isinstance(n, SourceNode) and n.id not in unread]

    for node in sources:
        ids = node.config.document_ids
        if node.config.mode == "project":
            if not ready:
                message = "the project has no ready documents"
                missing("no_ready_documents", message, node_id=node.id)
            continue
        for index, document_id in enumerate(ids):
            where = f"document_ids.{index}"
            if document_id not in known:  # a foreign id reads the same as an unknown one
                message = "this document is not in the project"
                facts.error("document_not_in_project", message, node_id=node.id, field=where)
            elif document_id not in ready:
                missing("no_ready_documents", "this document is not ready", node.id, where)

    if not sources or sources[0].config.mode == "project":
        chosen = set(ready)
    else:
        chosen = set(sources[0].config.document_ids) & set(ready)
    return sum(ready[i] for i in chosen), [i for i in chosen if ready[i] > 0]


async def _check_chunks(
    session: AsyncSession,
    project: Project,
    settings: Settings,
    graph: PipelineGraph,
    unread: set[str | None],
    selected: list[uuid.UUID],
    facts: ValidationReport,
) -> None:
    """Warn about what a run would do to the stored chunks of the `selected` documents: which it
    would chunk again (their rows carry another `config_hash`) and which have no chunks yet. The
    rows are the truth, not the settings last asked for: a chunker run that failed leaves those
    behind, and a run on chosen documents writes rows the settings do not describe. A project
    without any chunk has nothing to say here: nothing is searched and nothing is replaced."""
    chunkers = [n for n in graph.nodes if isinstance(n, ChunkerNode) and n.id not in unread]
    if not chunkers or not selected:
        return
    chunked = await session.scalar(select(Chunk.id).where(Chunk.project_id == project.id).limit(1))
    if chunked is None:
        return
    # One row per chunked document. The text is hashed where it is: none of it is loaded.
    digest = func.encode(func.sha256(func.convert_to(Document.extracted_text, "UTF8")), "hex")
    rows = (
        await session.execute(
            select(
                Document.id,
                func.count(func.distinct(Chunk.config_hash)),
                func.min(Chunk.config_hash),
                digest,
            )
            .join(Chunk, Chunk.document_id == Document.id)
            .where(Document.project_id == project.id, Document.id.in_(selected))
            .group_by(Document.id)
        )
    ).all()
    without = len(selected) - len(rows)
    sources = [n for n in graph.nodes if isinstance(n, SourceNode)]
    llm: LLM | None = None
    with contextlib.suppress(ProviderUnavailable):
        llm = get_llm(settings)

    for node in chunkers:
        config = node.config.to_chunk_config()
        embedders = [n for n in children_of(graph, node.id) if isinstance(n, EmbedderNode)]
        own = [
            catalogue.canonical(n.config.model or settings.default_embedding_model)
            for n in embedders
        ]
        key = chunking_service.model_context_key(
            config, own[0] if own else catalogue.canonical(settings.default_embedding_model), llm
        )
        replaced = sum(
            hashes != 1 or stored != chunking_service.config_hash_of(config, text_digest, key)
            for _, hashes, stored, text_digest in rows
        )
        if not replaced:
            continue
        message = (
            "1 file would be chunked again: a run replaces its chunks"
            if replaced == 1
            else f"{replaced} files would be chunked again: a run replaces their chunks"
        )
        if any(s.config.mode == "documents" for s in sources):
            model = chunking_service.resolve_embedding_model(project, None, settings)
            if model not in own:
                message += (
                    f"; the listed documents' new chunks are also embedded with the "
                    f"project's model {model}, so they stay in its search"
                )
        facts.warning("replaces_project_chunks", message, node_id=node.id)
    if without:
        message = (
            "1 file has no chunks yet: a run chunks it first, a test leaves it out"
            if without == 1
            else f"{without} files have no chunks yet: a run chunks them first, "
            "a test leaves them out"
        )
        facts.warning("files_without_chunks", message, node_id=(sources or chunkers)[0].id)
