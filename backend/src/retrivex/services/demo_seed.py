"""The demo account's data (X-DEMO-01): the sample corpus, chunked and embedded, the golden set,
one evaluation, one small benchmark and one pipeline.

It runs the same services and jobs as a user would, with the offline `fake` model and the hash
embedder whatever keys the server has, so it cannot spend money. The project carries a marker:
`PENDING` while the seed writes it and `DONE` once everything is there. A project left `PENDING`
is half a seed, so it is deleted and made again. Projects without the marker are never touched.
Nothing here logs passwords or document text.
"""

import asyncio
import json
import logging
import uuid
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import anyio
from sqlalchemy import func, select, text, true
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from retrivex.bench.config import DEFAULT_EMBEDDING_MODEL
from retrivex.bench.golden import parse_jsonl
from retrivex.chunking import ChunkConfig
from retrivex.config import Settings
from retrivex.db.models.chunk import Chunk
from retrivex.db.models.dataset import TestDataset
from retrivex.db.models.document import Document
from retrivex.db.models.evaluation import Evaluation
from retrivex.db.models.job import Job
from retrivex.db.models.pipeline import Pipeline
from retrivex.db.models.preset import Preset
from retrivex.db.models.project import Project
from retrivex.db.models.user import User
from retrivex.db.session import create_engine, create_sessionmaker
from retrivex.demo import DEFAULT_DEMO_PASSWORD, DEMO_EMAIL
from retrivex.ingest import processing as _processing  # noqa: F401  registers document.process
from retrivex.jobs import queue
from retrivex.jobs.worker import Worker
from retrivex.presets import service as preset_service
from retrivex.schemas.evaluations import BenchmarkCreate, EvaluationCreate
from retrivex.services import (
    chunking_service,
    dataset_service,
    evaluation_runs,
    ingestion,
    pipeline_store,
    project_jobs,
    project_removal,
    users,
)

logger = logging.getLogger(__name__)

MARKER = "demo_seed"
PENDING = 0
DONE = 1
PROJECT_NAME = "Acme demo"
DATASET_NAME = "Acme golden questions"
EVALUATION_NAME = "Hybrid retrieval"
BENCHMARK_NAME = "Semantic, keyword and hybrid"
PIPELINE_NAME = "Acme question answering"
PIPELINE_PRESET = "balanced-qa"
# Another worker may take a job of the seed; how long to wait for it.
JOB_WAIT_SECONDS = 900.0
_LOCK_KEY = "retrivex:demo_seed"
_UNLIMITED = 10**9


class SeedRefused(Exception):
    """The settings do not allow seeding."""


class SeedFailed(Exception):
    """A step of the seed did not complete; the next run starts again."""


@dataclass(frozen=True)
class SeedReport:
    status: Literal["off", "present", "seeded"]
    documents: int = 0
    chunks: int = 0
    questions: int = 0


def samples_dir() -> Path:
    """`samples/` of the repository; the image keeps the same layout."""
    return Path(__file__).resolve().parents[4] / "samples"


def offline_settings(settings: Settings) -> Settings:
    """A copy that can call no paid provider, and whose user limits do not stop the seed."""
    return settings.model_copy(
        update={
            "llm_provider": "fake",
            "llm_base_url": None,
            "llm_api_key": None,
            "openai_api_key": None,
            "cohere_api_key": None,
            "default_embedding_model": DEFAULT_EMBEDDING_MODEL,
            "enable_nli": False,
            "max_storage_mb_per_user": _UNLIMITED,
            "max_documents_per_user": _UNLIMITED,
            "max_datasets_per_user": _UNLIMITED,
        }
    )


def _password(settings: Settings) -> str:
    password = (
        DEFAULT_DEMO_PASSWORD
        if settings.demo_password is None
        else settings.demo_password.get_secret_value()
    )
    if (
        settings.environment == "production"
        and password == DEFAULT_DEMO_PASSWORD
        and not settings.allow_demo_credentials
    ):
        raise SeedRefused(
            "the demo password is published, so production does not accept it: set "
            "RETRIVEX_DEMO_PASSWORD, or RETRIVEX_ALLOW_DEMO_CREDENTIALS=true to use it anyway, "
            "or RETRIVEX_SEED_DEMO=false"
        )
    return password


async def seed_demo(settings: Settings, *, reset: bool = False) -> SeedReport:
    """Create what is missing of the demo. `reset` deletes the seeded project first. An existing
    account keeps its password."""
    if not settings.seed_demo:
        return SeedReport("off")
    password = _password(settings)
    offline = offline_settings(settings)
    engine = create_engine(offline)
    try:
        sessions = create_sessionmaker(engine)
        async with AsyncExitStack() as stack:
            # One seed at a time: a second one would delete the project the first is writing.
            lock = await stack.enter_async_context(engine.connect())
            await lock.execute(text("SELECT pg_advisory_lock(hashtext(:k))"), {"k": _LOCK_KEY})
            await lock.commit()
            try:
                return await _seed(sessions, offline, password, reset)
            finally:
                await lock.execute(
                    text("SELECT pg_advisory_unlock(hashtext(:k))"), {"k": _LOCK_KEY}
                )
                await lock.commit()
    finally:
        await engine.dispose()


async def _account(session: AsyncSession, password: str) -> User:
    user = await users.get_user_by_email(session, DEMO_EMAIL)
    if user is None:
        user = await users.create_user(session, DEMO_EMAIL, password)
    return user


async def _remove_seed(session: AsyncSession, settings: Settings, project: Project) -> None:
    pipelines = (
        await session.scalars(
            select(Pipeline).where(
                Pipeline.project_id == project.id, Pipeline.owner_id == project.owner_id
            )
        )
    ).all()
    for pipeline in pipelines:
        await pipeline_store.delete(session, pipeline)
    await project_removal.delete_project(session, settings, project)


async def _seed(
    sessions: async_sessionmaker[AsyncSession], settings: Settings, password: str, reset: bool
) -> SeedReport:
    async with sessions() as session:
        user = await _account(session, password)
        seeded = (
            await session.scalars(
                select(Project).where(
                    Project.owner_id == user.id, Project.corpus_config.has_key(MARKER)
                )
            )
        ).all()
        if not reset and any(p.corpus_config[MARKER] == DONE for p in seeded):
            return SeedReport("present")
        for project in seeded:
            await _remove_seed(session, settings, project)
        await preset_service.seed(session)

    project_id = await _upload_corpus(sessions, settings, user)
    # The account may have other jobs (people use the demo): they are left to the workers.
    worker = Worker(sessions, settings, owner_id=user.id, only=project_jobs.of_project(project_id))
    await _finish_jobs(sessions, worker)
    documents = await _require_ready(sessions, project_id)
    await _chunk(sessions, settings, user, project_id)
    await _finish_jobs(sessions, worker)
    chunks = await _require_embedded(sessions, project_id)
    questions = await _runs(sessions, settings, user, worker, project_id)
    await _pipeline(sessions, settings, user, project_id)
    await _mark_done(sessions, project_id)
    return SeedReport("seeded", documents=documents, chunks=chunks, questions=questions)


async def _upload_corpus(
    sessions: async_sessionmaker[AsyncSession], settings: Settings, user: User
) -> uuid.UUID:
    corpus = samples_dir() / "corpus"
    manifest: dict[str, Any] = json.loads(
        await anyio.Path(corpus / "manifest.json").read_text(encoding="utf-8")
    )
    async with sessions() as session:
        project = Project(
            owner_id=user.id,
            name=PROJECT_NAME,
            description="Sample documents of an invented company, loaded by the demo seed.",
            corpus_config={MARKER: PENDING},
        )
        session.add(project)
        await session.commit()
        for entry in manifest["documents"]:
            name = entry["file"]
            async with await anyio.open_file(corpus / name, "rb") as reader:
                await ingestion.upload_one(
                    session, settings, user, project_id=project.id, filename=name, reader=reader
                )
        return project.id


async def _finish_jobs(sessions: async_sessionmaker[AsyncSession], worker: Worker) -> None:
    """Run the seeded project's jobs until none is left queued or running."""
    async with asyncio.timeout(JOB_WAIT_SECONDS):
        while True:
            await worker.run_until_idle()
            async with sessions() as session:
                left = await session.scalar(
                    select(func.count())
                    .select_from(Job)
                    .where(
                        Job.owner_id == worker.owner_id,
                        Job.status.in_(queue.ACTIVE_STATUSES),
                        true() if worker.only is None else worker.only,
                    )
                )
            if not left:
                return
            await asyncio.sleep(1)  # a retry that is not due yet, or another worker's job


async def _require_ready(sessions: async_sessionmaker[AsyncSession], project_id: uuid.UUID) -> int:
    async with sessions() as session:
        rows = (
            await session.execute(
                select(Document.original_filename, Document.status).where(
                    Document.project_id == project_id
                )
            )
        ).all()
    failed = sorted(row.original_filename for row in rows if row.status != "ready")
    if failed or not rows:
        raise SeedFailed(f"sample files were not processed: {', '.join(failed) or 'none stored'}")
    return len(rows)


async def _preset(session: AsyncSession) -> Preset:
    return (
        await session.scalars(select(Preset).where(Preset.builtin_key == PIPELINE_PRESET))
    ).one()


async def _chunk(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    user: User,
    project_id: uuid.UUID,
) -> None:
    """With the pipeline preset's chunking, so running the seeded pipeline replaces nothing."""
    async with sessions() as session:
        preset = await _preset(session)
        chunker = preset.configuration["chunker"]
        project = await session.get_one(Project, project_id)
        await chunking_service.enqueue_chunk_run(
            session,
            settings,
            user,
            project,
            config=ChunkConfig(
                method=chunker["primary"],
                chunk_size=chunker["chunk_size"],
                overlap=chunker["overlap"],
            ),
            embedding_model=DEFAULT_EMBEDDING_MODEL,
            force=False,
        )


async def _require_embedded(
    sessions: async_sessionmaker[AsyncSession], project_id: uuid.UUID
) -> int:
    async with sessions() as session:
        project = await session.get_one(Project, project_id)
        chunks = await session.scalar(
            select(func.count()).select_from(Chunk).where(Chunk.project_id == project_id)
        )
    # The model is stored on the project only once every chunk has its vector.
    if not chunks or project.corpus_config.get("embedding_model") != DEFAULT_EMBEDDING_MODEL:
        raise SeedFailed("the sample files were not chunked and embedded")
    return chunks


async def _runs(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    user: User,
    worker: Worker,
    project_id: uuid.UUID,
) -> int:
    """Import the golden set, then evaluate and benchmark on it. Returns the question count."""
    golden = samples_dir() / "golden" / "acme.jsonl"
    items = parse_jsonl(await anyio.Path(golden).read_text(encoding="utf-8"))
    async with sessions() as session:
        project = await session.get_one(Project, project_id)
        rows, unresolved = await dataset_service.prepare_items(session, project_id, items)
        if unresolved:
            raise SeedFailed(f"{len(unresolved)} golden quotes are not in the sample files")
        dataset = TestDataset(
            owner_id=user.id,
            project_id=project_id,
            name=DATASET_NAME,
            description="Curated questions about the sample documents.",
            items=rows,
            source="imported",
        )
        session.add(dataset)
        await session.commit()
        evaluation = await evaluation_runs.enqueue_evaluation(
            session,
            settings,
            user,
            project,
            dataset,
            EvaluationCreate(name=EVALUATION_NAME, project_id=project_id, dataset_id=dataset.id),
        )
    await _finish_jobs(sessions, worker)
    await _require_completed(sessions, evaluation.id, "evaluation")
    async with sessions() as session:
        project = await session.get_one(Project, project_id)
        stored = await session.get_one(TestDataset, dataset.id)
        benchmark = await evaluation_runs.enqueue_benchmark(
            session,
            settings,
            user,
            project,
            stored,
            BenchmarkCreate(name=BENCHMARK_NAME, dataset_id=dataset.id),
        )
    await _finish_jobs(sessions, worker)
    await _require_completed(sessions, benchmark.id, "benchmark")
    return len(rows)


async def _require_completed(
    sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID, kind: str
) -> None:
    async with sessions() as session:
        run = await session.get_one(Evaluation, run_id)
    if run.status != "completed":
        raise SeedFailed(f"the demo {kind} did not complete: {run.error or run.status}")


async def _pipeline(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    user: User,
    project_id: uuid.UUID,
) -> None:
    async with sessions() as session:
        preset = await _preset(session)
        applied = await preset_service.apply(
            session,
            settings,
            user,
            str(preset.id),
            pipeline_name=PIPELINE_NAME,
            project_id=project_id,
        )
    if applied.validation.errors:
        codes = ", ".join(sorted({issue.code for issue in applied.validation.errors}))
        raise SeedFailed(f"the demo pipeline is not valid: {codes}")


async def _mark_done(sessions: async_sessionmaker[AsyncSession], project_id: uuid.UUID) -> None:
    async with sessions() as session:
        project = await session.get_one(Project, project_id, with_for_update=True)
        project.corpus_config = {**project.corpus_config, MARKER: DONE}
        await session.commit()
