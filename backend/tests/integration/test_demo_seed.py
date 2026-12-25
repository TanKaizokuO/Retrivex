"""The demo seed and the `migrate` / `seed-demo` commands. covers: X-DEMO-01"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from typer.testing import CliRunner

from retrivex.cli import app as cli_app
from retrivex.config import Settings, get_settings
from retrivex.db.models.chunk import Chunk
from retrivex.db.models.dataset import TestDataset
from retrivex.db.models.document import Document
from retrivex.db.models.evaluation import Evaluation
from retrivex.db.models.job import Job
from retrivex.db.models.pipeline import Pipeline
from retrivex.db.models.project import Project
from retrivex.db.models.user import User
from retrivex.db.session import create_engine, create_sessionmaker
from retrivex.demo import DEFAULT_DEMO_PASSWORD, DEMO_EMAIL
from retrivex.jobs import queue
from retrivex.services import demo_seed, users


def _settings(database_url: str, tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": database_url,
        "environment": "test",
        "upload_dir": str(tmp_path),
        "seed_demo": True,
        "job_backoff_base_seconds": 0,
    }
    return Settings(_env_file=None, **{**values, **overrides})


def _stored_files(root: Path) -> int:
    return sum(path.is_file() for path in root.rglob("*"))


async def _read(settings: Settings, work: Any) -> Any:
    engine = create_engine(settings)
    try:
        async with create_sessionmaker(engine)() as session:
            return await work(session)
    finally:
        await engine.dispose()


async def _state(session: AsyncSession) -> dict[str, list[Any]]:
    """Every row the seed makes, as (id, updated_at or status)."""
    state: dict[str, list[Any]] = {}
    for model in (User, Project, Document, TestDataset, Pipeline, Job):
        rows = await session.execute(select(model.id, model.updated_at))
        state[model.__tablename__] = sorted(tuple(row) for row in rows)
    for name, columns in (
        ("chunks", (Chunk.id, Chunk.document_id)),
        ("evaluations", (Evaluation.id, Evaluation.status)),
    ):
        state[name] = sorted(tuple(row) for row in await session.execute(select(*columns)))
    return state


async def test_seeds_every_part_offline_then_changes_nothing(
    database_url: str, tmp_path: Path
) -> None:
    # A server with paid providers configured: the seed must call none of them.
    settings = _settings(
        database_url,
        tmp_path,
        llm_provider="openai_compat",
        llm_base_url="http://paid.invalid/v1",
        llm_api_key="sk-paid",
        openai_api_key="sk-paid",
        cohere_api_key="paid",
        default_embedding_model="text-embedding-3-small",
        max_documents_per_user=1,  # the seed is not held to the visitor's limits
    )
    with respx.mock(assert_all_called=False) as network:
        report = await demo_seed.seed_demo(settings)
    assert not network.calls
    assert (report.status, report.documents, report.questions) == ("seeded", 9, 80)
    assert report.chunks > 9

    async def check(session: AsyncSession) -> None:
        user = (await session.scalars(select(User))).one()
        assert (user.email, user.role) == (DEMO_EMAIL, "user")
        project = (await session.scalars(select(Project))).one()
        assert project.corpus_config[demo_seed.MARKER] == demo_seed.DONE
        assert project.corpus_config["embedding_model"] == "retrivex-hash-384"
        assert project.total_chunks == report.chunks
        documents = (await session.scalars(select(Document))).all()
        assert {d.status for d in documents} == {"ready"} and len(documents) == 9
        dataset = (await session.scalars(select(TestDataset))).one()
        assert dataset.project_id == project.id and len(dataset.items) == 80
        runs = (await session.scalars(select(Evaluation))).all()
        assert {(r.kind, r.status) for r in runs} == {
            ("evaluation", "completed"),
            ("benchmark", "completed"),
        }
        benchmark = next(r for r in runs if r.kind == "benchmark")
        assert benchmark.summary is not None
        assert benchmark.summary["embedding_providers"] == {"retrivex-hash-384": "retrivex"}
        assert benchmark.summary["failed_cells"] == 0
        pipeline = (await session.scalars(select(Pipeline))).one()
        assert pipeline.project_id == project.id
        assert {j.status for j in (await session.scalars(select(Job))).all()} == {"completed"}

    await _read(settings, check)
    before = await _read(settings, _state)
    assert (await demo_seed.seed_demo(settings)).status == "present"
    assert await _read(settings, _state) == before


async def test_the_seed_runs_and_waits_for_its_own_jobs_only(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The demo account may have jobs of its own: the seed neither takes them nor waits for them
    (a stack that restarts would not come up while one of them runs)."""
    settings = _settings(database_url, tmp_path)
    monkeypatch.setattr(demo_seed, "JOB_WAIT_SECONDS", 60.0)

    async def own_jobs(session: AsyncSession) -> list[uuid.UUID]:
        user = await users.create_user(session, DEMO_EMAIL, DEFAULT_DEMO_PASSWORD)
        project = Project(owner_id=user.id, name="Mine")
        session.add(project)
        await session.commit()
        later = datetime.now(UTC) + timedelta(days=1)
        jobs = [
            await queue.enqueue(
                session,
                owner_id=user.id,
                kind="elsewhere",
                payload={"project_id": str(project.id)},
                run_after=run_after,
            )
            for run_after in (None, later)
        ]
        return [job.id for job in jobs]

    mine = await _read(settings, own_jobs)
    report = await demo_seed.seed_demo(settings)
    assert report.status == "seeded"

    async def read(session: AsyncSession) -> list[tuple[str, int]]:
        jobs = [await session.get_one(Job, job_id) for job_id in mine]
        return [(job.status, job.attempts) for job in jobs]

    assert await _read(settings, read) == [("queued", 0), ("queued", 0)]


async def test_half_finished_seed_is_made_again_and_reset_does_the_same(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(database_url, tmp_path)

    async def stop(*args: object) -> None:
        raise demo_seed.SeedFailed("stopped here")

    with monkeypatch.context() as patch:
        patch.setattr(demo_seed, "_pipeline", stop)
        with pytest.raises(demo_seed.SeedFailed):
            await demo_seed.seed_demo(settings)

    async def own_things(session: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
        """The demo project's marker, and a visitor's own project and another user's job."""
        half = (await session.scalars(select(Project))).one()
        assert half.corpus_config[demo_seed.MARKER] == demo_seed.PENDING
        user = (await session.scalars(select(User))).one()
        own = Project(owner_id=user.id, name="Mine", corpus_config={})
        other = User(email="other@example.com", password_hash="x")
        session.add_all([own, other])
        await session.flush()
        job = await queue.enqueue(session, owner_id=other.id, kind="noop", commit=False)
        await session.commit()
        return half.id, job.id

    half_id, job_id = await _read(settings, own_things)
    assert (await demo_seed.seed_demo(settings)).status == "seeded"

    async def repaired(session: AsyncSession) -> uuid.UUID:
        projects = (await session.scalars(select(Project))).all()
        assert sorted(p.name for p in projects) == [demo_seed.PROJECT_NAME, "Mine"]
        seeded = next(p for p in projects if p.name == demo_seed.PROJECT_NAME)
        assert seeded.id != half_id
        assert seeded.corpus_config[demo_seed.MARKER] == demo_seed.DONE
        assert len((await session.scalars(select(Document))).all()) == 9
        assert len((await session.scalars(select(TestDataset))).all()) == 1
        assert len((await session.scalars(select(Pipeline))).all()) == 1
        # Another user's queued job was not run by the seed.
        assert (await session.get_one(Job, job_id)).status == "queued"
        return seeded.id

    seeded_id = await _read(settings, repaired)
    assert not (tmp_path / str(half_id)).exists()
    assert (await demo_seed.seed_demo(settings, reset=True)).status == "seeded"

    async def reset(session: AsyncSession) -> None:
        projects = (await session.scalars(select(Project))).all()
        assert sorted(p.name for p in projects) == [demo_seed.PROJECT_NAME, "Mine"]
        assert seeded_id not in {p.id for p in projects}
        assert len((await session.scalars(select(Pipeline))).all()) == 1

    await _read(settings, reset)
    assert _stored_files(tmp_path) == 9


async def test_production_needs_the_opt_in_or_another_password(
    database_url: str, tmp_path: Path, client: httpx.AsyncClient
) -> None:
    secret = "a-long-enough-production-secret"
    refused = _settings(database_url, tmp_path, environment="production", secret_key=secret)
    with pytest.raises(demo_seed.SeedRefused):
        await demo_seed.seed_demo(refused)

    async def empty(session: AsyncSession) -> None:
        assert (await session.scalars(select(User))).all() == []

    await _read(refused, empty)
    own = _settings(
        database_url,
        tmp_path,
        environment="production",
        secret_key=secret,
        demo_password="another-password-1",
    )
    assert (await demo_seed.seed_demo(own)).status == "seeded"
    # The account keeps its password, whatever the settings say later.
    opted = _settings(
        database_url,
        tmp_path,
        environment="production",
        secret_key=secret,
        allow_demo_credentials=True,
    )
    assert (await demo_seed.seed_demo(opted, reset=True)).status == "seeded"
    for password, status in (("another-password-1", 200), (DEFAULT_DEMO_PASSWORD, 401)):
        answer = await client.post(
            "/api/v1/auth/login", json={"email": DEMO_EMAIL, "password": password}
        )
        assert answer.status_code == status, answer.text


async def test_commands(database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run(*args: str, **env: str) -> Any:
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        get_settings.cache_clear()
        return await asyncio.to_thread(CliRunner().invoke, cli_app, list(args))

    monkeypatch.chdir(tmp_path)  # no .env of the developer
    monkeypatch.setenv("RETRIVEX_DATABASE_URL", database_url)
    monkeypatch.setenv("RETRIVEX_UPLOAD_DIR", str(tmp_path))
    try:
        for _ in range(2):
            migrated = await run("migrate")
            assert migrated.exit_code == 0, migrated.output
        off = await run("seed-demo", RETRIVEX_SEED_DEMO="false")
        assert off.exit_code == 0 and "demo seed is off" in off.output
        refused = await run(
            "seed-demo",
            RETRIVEX_SEED_DEMO="true",
            RETRIVEX_ENVIRONMENT="production",
            RETRIVEX_SECRET_KEY="a-long-enough-production-secret",
        )
        assert refused.exit_code == 2 and "RETRIVEX_ALLOW_DEMO_CREDENTIALS" in refused.output
        seeded = await run("seed-demo", RETRIVEX_ALLOW_DEMO_CREDENTIALS="true")
        assert seeded.exit_code == 0 and "9 documents" in seeded.output, seeded.output
        again = await run("seed-demo")
        assert again.exit_code == 0 and "already there" in again.output
        monkeypatch.setattr("retrivex.cli.MIGRATE_WAIT_SECONDS", 0.0, raising=False)
        down = await run(
            "migrate", RETRIVEX_DATABASE_URL="postgresql+asyncpg://u:Zq9-hidden@127.0.0.1:1/x"
        )
        assert down.exit_code == 1 and "Zq9-hidden" not in down.output
    finally:
        get_settings.cache_clear()
