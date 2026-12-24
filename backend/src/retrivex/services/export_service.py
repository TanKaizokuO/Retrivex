"""Export a stored pipeline as a project that runs without Retrivex (F-EXP).

The saved graph is checked like a validation run without a project: no document checks and no
model call. What this server cannot run itself (a key, a model that is not enabled, the `local`
extra) is allowed, because the app runs elsewhere. The generator gets no settings: of the server
only the default embedding model's id reaches it, so no secret can.
"""

import uuid
from collections.abc import Callable

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.config import Settings
from retrivex.db.models.user import User
from retrivex.errors import AppError, ErrorCode
from retrivex.export import generator
from retrivex.pipeline.validate import parse_graph
from retrivex.services import pipeline_store

# What `validate` reports about this server, not about the pipeline. Techniques that cannot run
# anywhere are refused by `generator.flatten`.
SERVER_ONLY_CODES = frozenset({"model_unavailable", "model_not_allowed", "technique_unavailable"})


def _refused(code: str, message: str, node_id: str | None) -> AppError:
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        f"This pipeline cannot be exported: {message}",
        details={"reason": "export_unsupported", "code": code, "node_id": node_id},
    )


async def export_pipeline[T](
    session: AsyncSession,
    settings: Settings,
    user: User,
    pipeline_id: uuid.UUID,
    render: Callable[[generator.ExportConfig], T],
) -> T:
    """`render` (`generator.generate`, `docker_files`, ...) of the caller's saved pipeline. 404
    for another user's; 422 `export_unsupported` for a graph that cannot become an app."""
    pipeline = await pipeline_store.get_pipeline(session, user, pipeline_id)
    raw = {"nodes": pipeline.nodes, "edges": pipeline.edges, "settings": pipeline.settings}
    report = await pipeline_store.validate(session, settings, user, raw)
    for issue in report.errors:
        if issue.code not in SERVER_ONLY_CODES:
            raise _refused(issue.code, issue.message, issue.node_id)

    def build() -> T:
        graph, _ = parse_graph(raw["nodes"], raw["edges"], raw["settings"])
        assert graph is not None  # an unreadable graph is an error in the report
        return render(generator.flatten(graph, settings.default_embedding_model))

    try:
        return await anyio.to_thread.run_sync(build)
    except generator.ExportError as exc:
        raise _refused(exc.code, exc.message, exc.node_id) from None
