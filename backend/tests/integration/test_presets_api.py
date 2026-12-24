"""Presets against a real database: seeding, the routes, apply and running what was applied.

covers: F-PRE-01, F-PRE-02, F-PRE-03
"""

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import create_async_engine
from tests.evalkit import make_project, make_worker
from tests.integration.conftest import BACKEND_DIR

from retrivex.config import Settings
from retrivex.db.models import Pipeline, Preset
from retrivex.jobs.worker import Worker
from retrivex.main import create_app
from retrivex.presets import service
from retrivex.presets.graph import BuiltinPreset

API = "/api/v1/presets"
PIPELINES = "/api/v1/pipelines"
QUERY = "How long do refunds take?"
Headers = dict[str, str]
KEYS = sorted(p.builtin_key for p in service.load_builtins()[0])


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        database_url=database_url,
        environment="test",
        upload_dir=str(tmp_path / "uploads"),
        job_backoff_base_seconds=0,
        llm_provider="fake",
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def worker(app: FastAPI, settings: Settings) -> Worker:
    return make_worker(app, settings)


async def seed(app: FastAPI) -> service.SeedReport:
    async with app.state.sessionmaker() as session:
        return await service.seed(session)


@pytest.fixture
async def seeded(app: FastAPI) -> dict[str, str]:
    """The builtins are loaded; `{builtin_key: id}`."""
    await seed(app)
    return {key: str(row.id) for key, row in (await rows(app)).items()}


async def rows(app: FastAPI) -> dict[str, Preset]:
    async with app.state.sessionmaker() as session:
        found = (await session.execute(select(Preset))).scalars().all()
    return {str(p.builtin_key or p.name): p for p in found}


async def count(app: FastAPI, model: type[Pipeline] | type[Preset]) -> int:
    async with app.state.sessionmaker() as session:
        return (await session.execute(select(func.count()).select_from(model))).scalar_one()


async def change(app: FastAPI, key: str, **values: Any) -> None:
    async with app.state.sessionmaker() as session:
        await session.execute(update(Preset).where(Preset.builtin_key == key).values(**values))
        await session.commit()


async def make_admin(app: FastAPI, email: str) -> None:
    async with app.state.sessionmaker() as session:
        await session.execute(
            text("UPDATE users SET role = 'admin' WHERE email = :email"), {"email": email}
        )
        await session.commit()


@pytest.fixture
async def user(signup) -> Headers:  # type: ignore[no-untyped-def]
    return await signup("user@example.com")


@pytest.fixture
async def admin(app: FastAPI, signup) -> Headers:  # type: ignore[no-untyped-def]
    headers: Headers = await signup("admin@example.com")
    await make_admin(app, "admin@example.com")
    return headers


async def apply(
    client: httpx.AsyncClient, headers: Headers, ref: str, **body: Any
) -> httpx.Response:
    return await client.post(f"{API}/{ref}/apply", json=body, headers=headers)


async def pipeline_of(
    client: httpx.AsyncClient, headers: Headers, response: httpx.Response
) -> dict[str, Any]:
    assert response.status_code == 201, response.text
    found = await client.get(f"{PIPELINES}/{response.json()['pipeline_id']}", headers=headers)
    assert found.status_code == 200, found.text
    return dict(found.json())


def newer(monkeypatch: pytest.MonkeyPatch, version: int, description: str) -> None:
    """The files as a release with `version` of every preset would ship them."""
    presets = [
        p.model_copy(update={"version": version, "description": description})
        for p in service.load_builtins()[0]
    ]

    def load() -> tuple[list[BuiltinPreset], list[str]]:
        return presets, []

    monkeypatch.setattr(service, "load_builtins", load)


# -- seeding --------------------------------------------------------------------------------------


async def test_seeding_twice_changes_nothing(app: FastAPI) -> None:
    first = await seed(app)
    assert (first.inserted, first.updated, first.unchanged, first.failed_files) == (10, 0, 0, [])
    ids = {key: row.id for key, row in (await rows(app)).items()}
    second = await seed(app)
    assert (second.inserted, second.updated, second.unchanged) == (0, 0, 10)
    after = await rows(app)
    assert {key: row.id for key, row in after.items()} == ids
    assert sorted(after) == KEYS
    assert all(r.owner_id is None and r.is_public and not r.edited for r in after.values())


async def test_concurrent_seeds_insert_each_preset_once(app: FastAPI) -> None:
    reports = await asyncio.gather(*(seed(app) for _ in range(8)))
    assert sum(r.inserted for r in reports) == 10
    assert sum(r.updated for r in reports) == 0
    assert sum(r.unchanged for r in reports) == 70
    assert await count(app, Preset) == 10


async def test_several_processes_can_seed_at_once(app: FastAPI, database_url: str) -> None:
    env = {**os.environ, "RETRIVEX_DATABASE_URL": database_url}

    def run() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-c", "from retrivex.cli import app; app()", "seed-presets"],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )

    done = await asyncio.gather(*(asyncio.to_thread(run) for _ in range(4)))
    assert [p.returncode for p in done] == [0, 0, 0, 0], [p.stderr for p in done]
    assert sum("10 inserted" in p.stdout for p in done) >= 1
    assert await count(app, Preset) == 10
    again = await asyncio.to_thread(run)
    assert "presets: 0 inserted, 0 updated, 10 unchanged" in again.stdout


async def test_a_newer_version_updates_and_an_older_one_does_not(
    app: FastAPI, seeded: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    newer(monkeypatch, 3, "third")
    report = await seed(app)
    assert (report.inserted, report.updated, report.unchanged) == (0, 10, 0)
    newer(monkeypatch, 2, "second")  # an older process of a rolling deploy
    report = await seed(app)
    assert (report.updated, report.unchanged) == (0, 10)
    after = await rows(app)
    assert {(r.description, r.builtin_version) for r in after.values()} == {("third", 3)}
    assert {key: str(r.id) for key, r in after.items()} == seeded


async def test_an_admin_edit_survives_seeding(
    client: httpx.AsyncClient,
    app: FastAPI,
    admin: Headers,
    seeded: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = seeded["balanced-qa"]
    response = await client.patch(f"{API}/{pid}", json={"name": "Ours"}, headers=admin)
    assert response.status_code == 200, response.text
    assert response.json()["edited"] is True
    assert (await seed(app)).unchanged == 10
    newer(monkeypatch, 2, "from the release")
    report = await seed(app)
    assert (report.updated, report.unchanged) == (9, 1)
    after = await rows(app)
    assert (after["balanced-qa"].name, after["balanced-qa"].builtin_version) == ("Ours", 1)
    assert after["balanced-qa"].description != "from the release"
    assert after["semantic-search"].description == "from the release"


async def test_seeding_waits_for_an_edit_in_progress_and_keeps_it(
    app: FastAPI, seeded: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    newer(monkeypatch, 2, "from the release")
    async with app.state.sessionmaker() as session:
        await session.execute(
            update(Preset)
            .where(Preset.builtin_key == "balanced-qa")
            .values(description="ours", edited=True)
        )
        task = asyncio.create_task(seed(app))
        finished, _ = await asyncio.wait({task}, timeout=0.5)
        assert not finished  # it waits for the row lock
        await session.commit()
    report = await task
    assert (report.updated, report.unchanged) == (9, 1)
    assert (await rows(app))["balanced-qa"].description == "ours"


async def test_initialize_is_for_admins(
    client: httpx.AsyncClient, app: FastAPI, user: Headers, admin: Headers
) -> None:
    assert (await client.post(f"{API}/initialize")).status_code == 401
    refused = await client.post(f"{API}/initialize", headers=user)
    assert refused.status_code == 403 and await count(app, Preset) == 0
    done = await client.post(f"{API}/initialize", headers=admin)
    assert done.status_code == 200, done.text
    assert done.json() == {
        "message": "Loaded 10 presets",
        "inserted": 10,
        "updated": 0,
        "unchanged": 0,
        "failed_files": [],
    }


# -- startup --------------------------------------------------------------------------------------


async def start_and_stop(app: FastAPI) -> None:
    async with app.router.lifespan_context(app):
        pass


@pytest.mark.parametrize("enabled", [True, False])
async def test_startup_seeds_unless_turned_off(database_url: str, enabled: bool) -> None:
    app = create_app(Settings(database_url=database_url, run_worker=False, seed_presets=enabled))
    await start_and_stop(app)
    assert await count(app, Preset) == (10 if enabled else 0)
    await app.state.engine.dispose()


async def test_the_api_starts_without_the_presets_table(
    database_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    engine = create_async_engine(database_url)
    async with engine.begin() as conn:
        await conn.execute(text("ALTER TABLE presets RENAME TO presets_hidden"))
    try:
        app = create_app(Settings(database_url=database_url, run_worker=False))
        await start_and_stop(app)
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("ALTER TABLE presets_hidden RENAME TO presets"))
        await engine.dispose()
    out = capsys.readouterr().out
    assert "presets were not seeded" in out and "ProgrammingError" in out


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+asyncpg://retrivex:s3cret-pw@127.0.0.1:1/retrivex",  # nothing listens
        "postgresql+asyncpg://retrivex:s3cret-pw@no-such-host.invalid/retrivex",
    ],
)
async def test_the_api_starts_when_the_database_is_down(
    url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    app = create_app(Settings(database_url=url))
    await start_and_stop(app)
    out = capsys.readouterr().out
    assert "presets were not seeded" in out and "s3cret-pw" not in out


async def test_a_database_that_does_not_answer_does_not_hold_up_the_start(
    database_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def hang(session: object) -> service.SeedReport:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(service, "seed", hang)
    monkeypatch.setattr(service, "SEED_TIMEOUT_SECONDS", 0.1)
    app = create_app(Settings(database_url=database_url, run_worker=False))
    await asyncio.wait_for(start_and_stop(app), timeout=10)
    assert "presets were not seeded" in capsys.readouterr().out


def test_the_cli_fails_when_the_database_is_down() -> None:
    url = "postgresql+asyncpg://retrivex:s3cret-pw@127.0.0.1:1/retrivex"
    done = subprocess.run(
        [sys.executable, "-c", "from retrivex.cli import app; app()", "seed-presets"],
        env={**os.environ, "RETRIVEX_DATABASE_URL": url},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 1
    assert "database error" in done.stderr
    assert "s3cret-pw" not in done.stdout + done.stderr


# -- reading and visibility -----------------------------------------------------------------------


async def test_list_and_detail(
    client: httpx.AsyncClient, user: Headers, seeded: dict[str, str]
) -> None:
    assert (await client.get(API)).status_code == 401
    assert (await client.get(f"{API}/{seeded['balanced-qa']}")).status_code == 401
    page = (await client.get(API, headers=user)).json()
    assert page["total"] == 10 and len(page["items"]) == 10
    order = [(i["category"], i["name"]) for i in page["items"]]
    assert order == sorted(order)
    assert set(page["items"][0]) == {
        "id",
        "builtin_key",
        "name",
        "category",
        "description",
        "tags",
        "use_cases",
        "thumbnail_url",
        "expected_metrics",
    }
    assert all(i["expected_metrics"]["measured"] is False for i in page["items"])
    two = (await client.get(API, params={"page": 2, "per_page": 4}, headers=user)).json()
    assert [i["id"] for i in two["items"]] == [i["id"] for i in page["items"][4:8]]
    chatbot = (await client.get(API, params={"category": "chatbot"}, headers=user)).json()
    assert [i["builtin_key"] for i in chatbot["items"]] == ["chatbot-memory", "customer-support"]
    bad = await client.get(API, params={"category": "other"}, headers=user)
    assert bad.status_code == 422

    detail = (await client.get(f"{API}/{seeded['code-documentation']}", headers=user)).json()
    assert detail["configuration"]["chunker"]["primary"] == "code_aware"
    assert detail["configuration"]["reranker"] is None
    assert detail["document_types"] and detail["limitations"]
    assert detail["edited"] is False and detail["is_public"] is True
    recommended = detail["recommended"]
    assert recommended["embedding_model"] == {
        "model": "text-embedding-3-small",
        "available": False,
        "reason": "OPENAI_API_KEY is not set",
    }
    assert recommended["reranker"]["config"]["primary"] == "cross_encoder"
    assert recommended["llm_model"]["available"] is False and recommended["llm_model"]["reason"]
    default = (await client.get(f"{API}/default", headers=user)).json()
    assert default["id"] == seeded["balanced-qa"]


async def test_hidden_and_foreign_presets_are_404(
    client: httpx.AsyncClient,
    app: FastAPI,
    signup,  # type: ignore[no-untyped-def]
    user: Headers,
    admin: Headers,
    seeded: dict[str, str],
) -> None:
    owner = await signup("owner@example.com")
    owner_id = (await client.get("/api/v1/auth/me", headers=owner)).json()["id"]
    await change(app, "balanced-qa", is_public=False)
    async with app.state.sessionmaker() as session:
        source = await session.get(Preset, uuid.UUID(seeded["semantic-search"]))
        own = Preset(
            owner_id=uuid.UUID(owner_id),
            name="Mine",
            category="qa",
            configuration=source.configuration,
            is_public=False,
        )
        session.add(own)
        await session.commit()
        foreign = str(own.id)

    hidden = seeded["balanced-qa"]
    for headers, ref in ((user, hidden), (user, "default"), (user, foreign), (admin, foreign)):
        assert (await client.get(f"{API}/{ref}", headers=headers)).status_code == 404
        assert (await apply(client, headers, ref)).status_code == 404
    patched = await client.patch(f"{API}/{foreign}", json={"name": "x"}, headers=admin)
    assert patched.status_code == 404
    listed = (await client.get(API, headers=user)).json()
    assert listed["total"] == 9 and hidden not in [i["id"] for i in listed["items"]]
    assert await count(app, Pipeline) == 0

    # an admin sees every builtin, the owner their own preset (which has no metrics)
    assert (await client.get(f"{API}/default", headers=admin)).status_code == 200
    assert (await apply(client, admin, hidden)).status_code == 201
    mine = await client.get(f"{API}/{foreign}", headers=owner)
    assert mine.status_code == 200, mine.text
    assert mine.json()["expected_metrics"] is None and mine.json()["builtin_key"] is None
    assert mine.json()["recommended"] == {
        "embedding_model": None,
        "reranker": None,
        "llm_model": None,
    }
    made = await pipeline_of(client, owner, await apply(client, owner, foreign))
    assert made["settings"]["origin"] == {"kind": "preset", "ref": foreign}


# -- editing --------------------------------------------------------------------------------------


async def test_only_an_admin_edits_and_only_builtins(
    client: httpx.AsyncClient,
    app: FastAPI,
    user: Headers,
    admin: Headers,
    seeded: dict[str, str],
) -> None:
    url = f"{API}/{seeded['balanced-qa']}"
    for ref in (seeded["balanced-qa"], str(uuid.uuid4()), "nonsense"):
        refused = await client.patch(f"{API}/{ref}", json={"name": "x"}, headers=user)
        assert refused.status_code == 403
    assert not (await rows(app))["balanced-qa"].edited

    async with app.state.sessionmaker() as session:
        row = await session.get(Preset, uuid.UUID(seeded["semantic-search"]))
        plain = Preset(name="Plain", category="qa", configuration=row.configuration)
        session.add(plain)
        await session.commit()
    not_builtin = await client.patch(f"{API}/{plain.id}", json={"name": "x"}, headers=admin)
    assert not_builtin.status_code == 400

    current = (await client.get(url, headers=admin)).json()
    for body in ({}, {"name": current["name"], "configuration": current["configuration"]}):
        same = await client.patch(url, json=body, headers=admin)
        assert same.status_code == 200 and same.json()["edited"] is False, same.text

    for body in ({"name": None}, {"name": " "}, {"category": "search"}, {"configuration": {}}):
        assert (await client.patch(url, json=body, headers=admin)).status_code == 422, body
    broken = current["configuration"]
    broken["chunker"] = {"primary": "no_such_chunker"}
    bad = await client.patch(url, json={"configuration": broken}, headers=admin)
    assert bad.status_code == 422
    assert bad.json()["error"]["details"]["errors"][0]["loc"] == [
        "body",
        "configuration",
        "chunker",
        "primary",
    ]
    assert not (await rows(app))["balanced-qa"].edited

    good = current["configuration"]
    good["chunker"] = {"primary": "recursive", "chunk_size": 800, "overlap": 80}
    body = {"configuration": good, "description": None, "tags": ["ours"], "is_public": False}
    done = await client.patch(f"{API}/default", json=body, headers=admin)
    assert done.status_code == 200, done.text
    out = done.json()
    assert out["edited"] is True and out["is_public"] is False
    assert out["description"] is None and out["tags"] == ["ours"]
    assert out["configuration"]["chunker"]["chunk_size"] == 800


# -- apply ----------------------------------------------------------------------------------------


async def test_apply_default_makes_a_draft(
    client: httpx.AsyncClient, user: Headers, seeded: dict[str, str]
) -> None:
    project = (await client.post("/api/v1/projects", json={"name": "p"}, headers=user)).json()
    response = await apply(client, user, "default", project_id=project["id"])
    made = await pipeline_of(client, user, response)
    body = response.json()
    assert body["message"] == "Pipeline created from preset"
    assert body["pipeline_name"] == "General Purpose QA Pipeline" == made["name"]
    assert body["validation"]["valid"] is True  # an empty project is only a warning
    assert made["preset_id"] == seeded["balanced-qa"] and made["project_id"] == project["id"]
    assert made["status"] == "draft" and made["version"] == 1
    assert made["description"] == "Created from preset: General Purpose QA"
    assert [n["type"] for n in made["nodes"]] == [
        "source",
        "chunker",
        "embedder",
        "vector_store",
        "retriever",
        "generator",
    ]
    assert made["edges"][0]["id"] == "e_source-1_chunker-1"
    assert made["settings"]["origin"] == {"kind": "preset", "ref": "balanced-qa"}

    named = await apply(client, user, seeded["semantic-search"], pipeline_name="  Mine  ")
    assert named.json()["pipeline_name"] == "Mine"
    codes = [w["code"] for w in named.json()["validation"]["warnings"]]
    assert "project_required" in codes


async def test_apply_refuses_bad_requests_without_writing(
    client: httpx.AsyncClient,
    app: FastAPI,
    signup,  # type: ignore[no-untyped-def]
    user: Headers,
    seeded: dict[str, str],
) -> None:
    other = await signup("other@example.com")
    foreign = (await client.post("/api/v1/projects", json={"name": "p"}, headers=other)).json()
    config = (await client.get(f"{API}/default", headers=user)).json()["configuration"]

    assert (await apply(client, user, "not-a-uuid")).status_code == 400
    assert (await client.get(f"{API}/not-a-uuid", headers=user)).status_code == 400
    assert (await apply(client, user, str(uuid.uuid4()))).status_code == 404
    for project in (foreign["id"], str(uuid.uuid4())):
        assert (await apply(client, user, "default", project_id=project)).status_code == 404
    for body in (
        {"pipeline_name": " "},
        {"pipeline_name": "x" * 256},
        {"pipeline_name": "a\x00b"},
        {"config_override": {}},
        {"config_override": {**config, "retriever": {"score_threshold": 1}}},
        {"config_override": config, "use_recommended": True},
        {"preset_id": "x"},
    ):
        assert (await apply(client, user, "default", **body)).status_code == 422, body

    unknown = {**config, "retriever": {"primary": "no_such_search"}}
    bad = await apply(client, user, "default", config_override=unknown)
    assert bad.status_code == 422
    assert bad.json()["error"]["details"]["errors"][0]["loc"] == [
        "body",
        "config_override",
        "retriever",
        "primary",
    ]
    assert await count(app, Pipeline) == 0


async def test_an_override_replaces_the_whole_configuration(
    client: httpx.AsyncClient, app: FastAPI, user: Headers, seeded: dict[str, str]
) -> None:
    before = (await rows(app))["customer-support"].configuration
    override = {
        "chunker": {},
        "embedder": {},
        "retriever": {"primary": "keyword"},
        "reranker": {"primary": "bm25"},
        "generator": {},
    }
    response = await apply(client, user, seeded["customer-support"], config_override=override)
    made = await pipeline_of(client, user, response)
    assert made["description"] == "Created from preset: Customer Support Bot (customised)"
    configs = {n["type"]: n["config"] for n in made["nodes"]}
    assert len(made["nodes"]) == 7
    assert configs["retriever"]["primary"] == "keyword"
    # nothing of the preset is merged in: its augmentation, top_k and sizes are gone
    assert configs["retriever"]["augmentation"] is None and configs["retriever"]["top_k"] is None
    assert configs["chunker"]["chunk_size"] == 512 and configs["generator"]["temperature"] == 0.7
    assert (await rows(app))["customer-support"].configuration == before


async def test_recommended_models_that_cannot_run_are_findings(
    client: httpx.AsyncClient, user: Headers, seeded: dict[str, str]
) -> None:
    response = await apply(client, user, seeded["legal-document-qa"], use_recommended=True)
    made = await pipeline_of(client, user, response)
    configs = {n["type"]: n["config"] for n in made["nodes"]}
    assert configs["embedder"]["model"] == "text-embedding-3-large"
    assert configs["reranker"]["primary"] == "cross_encoder"
    assert configs["retriever"]["top_k"] == 20 and configs["generator"]["model"] is None
    validation = response.json()["validation"]
    assert validation["valid"] is False
    assert "model_unavailable" in [e["code"] for e in validation["errors"]]


async def test_deleting_a_preset_keeps_its_pipelines(
    client: httpx.AsyncClient, app: FastAPI, user: Headers, seeded: dict[str, str]
) -> None:
    made = await pipeline_of(client, user, await apply(client, user, "default"))
    async with app.state.sessionmaker() as session:
        await session.delete(await session.get(Preset, uuid.UUID(seeded["balanced-qa"])))
        await session.commit()
    after = await client.get(f"{PIPELINES}/{made['id']}", headers=user)
    assert after.status_code == 200 and after.json()["preset_id"] is None


async def test_every_preset_runs_on_the_sample_corpus(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
    seeded: dict[str, str],
) -> None:
    headers = await signup()
    project = await make_project(client, headers, worker, chunk=False)
    results: dict[str, tuple[str, str | None, bool]] = {}
    for key, preset_id in sorted(seeded.items()):
        response = await apply(client, headers, preset_id, project_id=project)
        assert response.status_code == 201, response.text
        validation = response.json()["validation"]
        assert validation["errors"] == [], (key, validation)
        pipeline = response.json()["pipeline_id"]
        started = await client.post(
            f"{PIPELINES}/{pipeline}/runs", json={"query": QUERY}, headers=headers
        )
        assert started.status_code == 202, (key, started.text)
        await worker.run_until_idle()
        run = (
            await client.get(
                f"{PIPELINES}/{pipeline}/runs/{started.json()['run_id']}", headers=headers
            )
        ).json()
        answers = (run["output"] or {}).get("answers", [])
        answered = len(answers) == 1 and answers[0]["status"] == "ok" and bool(answers[0]["text"])
        results[key] = (run["status"], run["error"], answered)
    assert results == {key: ("completed", None, True) for key in KEYS}


# -- migration ------------------------------------------------------------------------------------


def test_migration_0010_clears_orphans_and_downgrades(database_url: str) -> None:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "src/retrivex/db/migrations"))
    config.attributes["sqlalchemy_url"] = database_url
    owner, pipeline, orphan = (uuid.uuid4() for _ in range(3))

    async def sql(statement: str, **params: object) -> list[Any]:
        engine = create_async_engine(database_url)
        try:
            async with engine.begin() as conn:
                result = await conn.execute(text(statement), params)
                return list(result.all()) if result.returns_rows else []
        finally:
            await engine.dispose()

    has_table = "SELECT to_regclass('public.presets') IS NOT NULL"
    preset_of = "SELECT preset_id FROM pipelines WHERE id = :id"
    try:
        command.downgrade(config, "0009")
        assert asyncio.run(sql(has_table))[0][0] is False
        asyncio.run(
            sql(
                "INSERT INTO users (id, email, password_hash, role) "
                "VALUES (:id, 'm@example.com', 'x', 'user')",
                id=owner,
            )
        )
        asyncio.run(
            sql(
                "INSERT INTO pipelines (id, owner_id, name, preset_id) "
                "VALUES (:id, :owner, 'p', :preset)",
                id=pipeline,
                owner=owner,
                preset=orphan,
            )
        )
        command.upgrade(config, "head")
        assert asyncio.run(sql(preset_of, id=pipeline))[0][0] is None
        command.downgrade(config, "0009")
        assert asyncio.run(sql(has_table))[0][0] is False
        assert asyncio.run(sql(preset_of, id=pipeline)) == [(None,)]  # the pipeline stays
    finally:
        command.upgrade(config, "head")  # put the schema back for the tests that follow
    assert asyncio.run(sql(has_table))[0][0] is True
