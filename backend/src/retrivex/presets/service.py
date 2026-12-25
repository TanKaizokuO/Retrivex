"""Stored presets: seeding, visibility, admin edits and apply (F-PRE-01..03).

Seeding is safe with many processes: one upsert per preset, in `builtin_key` order (the same lock
order everywhere), and the unique key decides who inserts. A row is replaced only by a higher
version and never once an admin has edited it. Its id never changes, so pipelines keep their link.

Who sees a preset: everyone a public one, its owner their own, an admin every builtin. Any other id
is 404.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from importlib import resources
from importlib.resources.abc import Traversable
from typing import Any

import anyio
from sqlalchemy import Boolean, ColumnElement, and_, func, literal_column, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from retrivex.clip import MAX_LISTED_ERRORS
from retrivex.config import Settings
from retrivex.cost.estimate import Volume
from retrivex.db.models.pipeline import Pipeline
from retrivex.db.models.preset import Preset
from retrivex.db.models.user import User
from retrivex.errors import AppError, ErrorCode
from retrivex.pipeline.validate import ValidationReport, validate_graph
from retrivex.presets.graph import (
    BuiltinPreset,
    PresetConfiguration,
    Recommended,
    to_graph,
    with_recommended,
)
from retrivex.providers.allowlist import allowed_llm_models, real_llm_configured
from retrivex.providers.embeddings import catalogue
from retrivex.providers.errors import ProviderUnavailable
from retrivex.providers.llm.base import get_llm
from retrivex.recommend import vocabulary
from retrivex.rerank import registry as rerank_registry
from retrivex.safe_errors import describe_database_error
from retrivex.services import pipeline_store

logger = logging.getLogger(__name__)

DEFAULT_REF = "default"
DEFAULT_KEY = "balanced-qa"
SEED_TIMEOUT_SECONDS = 15.0  # a database that does not answer must not hold up the start
_CONTENT = (
    "name",
    "category",
    "description",
    "use_cases",
    "document_types",
    "tags",
    "limitations",
    "configuration",
    "recommended",
    "expected_metrics",
)
# What an override or an admin edit may not name, and so is 422 rather than a saved finding. An
# unavailable model or technique is saved: the draft's validation says why it cannot run.
_REFUSED = frozenset({"unknown_technique", "unknown_model", "invalid_parameters"})


@dataclass
class SeedReport:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    failed_files: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Applied:
    pipeline: Pipeline
    validation: ValidationReport


# -- the files -------------------------------------------------------------------------------------


def builtin_dir() -> Traversable:
    return resources.files("retrivex.presets").joinpath("builtin")


def load_builtins() -> tuple[list[BuiltinPreset], list[str]]:
    """The presets of the files, and the names of the files that could not be loaded: a bad file
    is skipped, and the others still load."""
    presets: list[BuiltinPreset] = []
    failed: list[str] = []
    files = (f for f in builtin_dir().iterdir() if f.name.endswith(".json"))
    for path in sorted(files, key=lambda f: f.name):
        try:
            preset = BuiltinPreset.model_validate(json.loads(path.read_text(encoding="utf-8")))
            if path.name != f"{preset.builtin_key}.json":
                raise ValueError("the file is not named after its builtin_key")
        except (OSError, ValueError) as exc:  # JSON, encoding and pydantic errors are ValueError
            logger.error(
                "preset file %s was skipped", path.name, extra={"error_type": type(exc).__name__}
            )
            failed.append(path.name)
        else:
            presets.append(preset)
    return presets, failed


# -- seeding ---------------------------------------------------------------------------------------


async def seed(session: AsyncSession) -> SeedReport:
    """Insert the missing builtins and replace the unedited rows of an older version, in one
    transaction. Commits."""
    presets, failed = load_builtins()
    report = SeedReport(failed_files=failed)
    for preset in sorted(presets, key=lambda p: p.builtin_key):
        data = preset.model_dump(mode="json")
        stmt = insert(Preset).values(
            id=uuid.uuid4(),
            builtin_key=preset.builtin_key,
            builtin_version=preset.version,
            **{name: data[name] for name in _CONTENT},
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[Preset.builtin_key],
            set_={
                **{name: stmt.excluded[name] for name in (*_CONTENT, "builtin_version")},
                "updated_at": func.now(),
            },
            where=and_(
                Preset.edited.is_(False), Preset.builtin_version < stmt.excluded.builtin_version
            ),
        )
        # `xmax` is 0 for a row this statement inserted; no row at all means nothing changed.
        inserted = await session.scalar(stmt.returning(literal_column("(xmax = 0)", Boolean)))
        if inserted is None:
            report.unchanged += 1
        elif inserted:
            report.inserted += 1
        else:
            report.updated += 1
    await session.commit()
    return report


async def seed_at_startup(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    """`seed`, but a missing table or an unreachable database only logs: the API still starts and
    `/health` reports the database."""
    try:
        async with asyncio.timeout(SEED_TIMEOUT_SECONDS), sessionmaker() as session:
            report = await seed(session)
    except (SQLAlchemyError, OSError) as exc:  # TimeoutError is an OSError
        logger.warning(
            "presets were not seeded", extra={"error_type": describe_database_error(exc)}
        )
        return
    logger.info(
        "presets seeded: %d inserted, %d updated, %d unchanged",
        report.inserted,
        report.updated,
        report.unchanged,
    )


# -- reading ---------------------------------------------------------------------------------------


def _visible(user: User) -> ColumnElement[bool]:
    conditions = [Preset.is_public.is_(True), Preset.owner_id == user.id]
    if user.is_admin:
        conditions.append(Preset.builtin_key.is_not(None))
    return or_(*conditions)


async def list_visible(
    session: AsyncSession, user: User, category: str | None, page: int, per_page: int
) -> tuple[Sequence[Preset], int]:
    conditions = [_visible(user)]
    if category is not None:
        conditions.append(Preset.category == category)
    total = (
        await session.execute(select(func.count()).select_from(Preset).where(*conditions))
    ).scalar_one()
    rows = (
        await session.execute(
            select(Preset)
            .where(*conditions)
            .order_by(Preset.category, Preset.name, Preset.id)
            .limit(per_page)
            .offset((page - 1) * per_page)
        )
    ).scalars()
    return rows.all(), total


async def get_visible(session: AsyncSession, user: User, ref: str, *, lock: bool = False) -> Preset:
    """The preset `ref` (an id, or `default`) if the caller may see it. 400 for a malformed id,
    else 404. `lock` keeps its row locked until the transaction ends."""
    if ref == DEFAULT_REF:
        match = Preset.builtin_key == DEFAULT_KEY
    else:
        try:
            match = Preset.id == uuid.UUID(ref)
        except ValueError:
            raise AppError(
                ErrorCode.BAD_REQUEST, f"preset_id must be a UUID or '{DEFAULT_REF}'"
            ) from None
    stmt = select(Preset).where(match, _visible(user))
    if lock:
        stmt = stmt.with_for_update()
    preset = (await session.execute(stmt)).scalar_one_or_none()
    if preset is None:
        raise AppError(
            ErrorCode.NOT_FOUND, "Preset not found", details={"resource": "preset", "id": ref}
        )
    return preset


def recommended_view(recommended: dict[str, Any], settings: Settings) -> dict[str, Any]:
    """The stored recommendation with whether each part can be used on this server, and why not."""
    choice = Recommended.model_validate(recommended)

    def item(value: dict[str, Any], reason: str | None) -> dict[str, Any]:
        return {**value, "available": reason is None, "reason": reason}

    out: dict[str, Any] = {"embedding_model": None, "reranker": None, "llm_model": None}
    if choice.embedding_model is not None:
        model_id = catalogue.canonical(choice.embedding_model)
        spec = catalogue.find_spec(model_id)
        if spec is None:
            reason: str | None = "not a model this build can run"
        else:
            _, reason = catalogue.availability(spec, settings)
            if reason is None and not catalogue.is_listed(spec, settings):
                reason = catalogue.NOT_LISTED_REASON
        out["embedding_model"] = item({"model": choice.embedding_model}, reason)
    if choice.reranker is not None:
        info = rerank_registry.get_info(choice.reranker.primary)
        _, reason = rerank_registry.status_of(info)
        out["reranker"] = item({"config": choice.reranker}, reason)
    if choice.llm_model is not None:
        out["llm_model"] = item(
            {"model": choice.llm_model}, _llm_reason(choice.llm_model, settings)
        )
    return out


def _llm_reason(model: str, settings: Settings) -> str | None:
    try:
        get_llm(settings)
    except ProviderUnavailable as exc:
        return exc.message
    if not real_llm_configured(settings):
        return "no language model provider is configured: the offline `fake` model answers"
    if model not in allowed_llm_models(settings):
        return "not enabled on this server (RETRIVEX_ALLOWED_LLM_MODELS)"
    return None


# -- editing and applying --------------------------------------------------------------------------


async def _check_configuration(
    configuration: PresetConfiguration, settings: Settings, field_name: str
) -> None:
    """422 for a technique, model id or parameter the engine does not know. No model is called."""
    graph = to_graph(configuration, ref="check")

    def check() -> ValidationReport:  # builds registries and rerankers: off the event loop
        return validate_graph(graph, vocabulary.build(settings), settings, Volume(0))

    report = await anyio.to_thread.run_sync(check)
    types = {node.id: node.type for node in graph.nodes}
    refused = [(i.node_id, i) for i in report.errors if i.code in _REFUSED and i.node_id]
    if not refused:
        return
    errors = [
        {
            "loc": ["body", field_name, types[node_id], *(issue.field or "").split(".")],
            "msg": issue.message,
            "type": issue.code,
        }
        for node_id, issue in refused[:MAX_LISTED_ERRORS]
    ]
    details: dict[str, Any] = {"errors": errors}
    if len(refused) > MAX_LISTED_ERRORS:
        details["omitted"] = len(refused) - MAX_LISTED_ERRORS
    raise AppError(ErrorCode.VALIDATION_ERROR, "Request validation failed", details=details)


async def update(
    session: AsyncSession,
    settings: Settings,
    user: User,
    ref: str,
    changes: dict[str, Any],
) -> Preset:
    """An admin's edit of a builtin. A real change sets `edited`, and seeding leaves the row alone
    from then on. Commits."""
    configuration: PresetConfiguration | None = changes.get("configuration")
    if configuration is not None:
        await _check_configuration(configuration, settings, "configuration")
        changes = {**changes, "configuration": configuration.model_dump(mode="json")}
    preset = await get_visible(session, user, ref, lock=True)
    if preset.builtin_key is None:
        raise AppError(ErrorCode.BAD_REQUEST, "Only builtin presets can be edited")
    for name, value in changes.items():
        # as JSON text: in Python `1 == True == 1.0`, which would lose an edit
        if json.dumps(getattr(preset, name), sort_keys=True) != json.dumps(value, sort_keys=True):
            setattr(preset, name, value)
            preset.edited = True
    await session.commit()
    return preset


async def apply(
    session: AsyncSession,
    settings: Settings,
    user: User,
    ref: str,
    *,
    pipeline_name: str | None = None,
    project_id: uuid.UUID | None = None,
    config_override: PresetConfiguration | None = None,
    use_recommended: bool = False,
) -> Applied:
    """Save a draft pipeline made from the preset, and validate it. The draft is saved even when
    the validation finds errors, so the caller can fix it. No model is called. Commits."""
    preset = await get_visible(session, user, ref)
    if project_id is not None:  # before anything is written
        await pipeline_store.check_project(session, user, project_id)
    description = f"Created from preset: {preset.name}"
    if config_override is not None:
        await _check_configuration(config_override, settings, "config_override")
        configuration = config_override
        description += " (customised)"
    else:
        configuration = PresetConfiguration.model_validate(preset.configuration)
    if use_recommended:
        configuration = with_recommended(
            configuration, Recommended.model_validate(preset.recommended)
        )
    graph = to_graph(configuration, ref=preset.builtin_key or str(preset.id))
    pipeline = await pipeline_store.create(
        session,
        user,
        name=pipeline_name or f"{preset.name} Pipeline",
        description=description,
        project_id=project_id,
        preset_id=preset.id,
        graph=graph,
    )
    report = await pipeline_store.validate(
        session,
        settings,
        user,
        {key: getattr(pipeline, key) for key in pipeline_store.GRAPH_KEYS},
        project_id,
    )
    return Applied(pipeline, report)
