# covers: F-EXP-01, F-EXP-02, F-EXP-03, F-EXP-04
"""Code export of stored pipelines: the routes, and the exported project run on its own.

The test environment has `retrivex` installed, so the exported app is run with it blocked from
import: a leftover import would then fail instead of being served by the server's own code.
"""

import io
import json
import os
import py_compile
import shutil
import subprocess
import sys
import uuid
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text as sql
from tests.evalkit import make_project, make_worker

from retrivex.config import Settings
from retrivex.main import create_app
from retrivex.pipeline.build import linear_graph
from retrivex.pipeline.nodes import preview
from retrivex.presets import service as preset_service
from retrivex.presets.graph import to_graph
from retrivex.retrieval.base import RetrievalFilters
from retrivex.retrieval.memory_backend import MemoryChunk, MemorySearchBackend
from retrivex.services import query_service

API = "/api/v1/pipelines"
ROOT = Path(__file__).resolve().parents[3]
CORPUS = ROOT / "samples" / "corpus"
DOCUMENTS = ("faq.txt", "release_notes.md", "incident_report.pdf")
QUESTION = "How long are backups retained?"
Headers = dict[str, str]

# Runs `app.py` of the current folder as `python app.py` would, with `retrivex` blocked.
RUN_APP = (
    "import sys, runpy; sys.modules['retrivex'] = None; sys.path.insert(0, '.'); "
    "sys.argv = ['app.py', *sys.argv[1:]]; runpy.run_path('app.py', run_name='__main__')"
)


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        database_url=database_url,
        environment="test",
        llm_provider="fake",
        upload_dir=str(tmp_path / "uploads"),
        job_backoff_base_seconds=0,
        rate_limit_per_minute=10_000,
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


def preset(key: str) -> dict[str, Any]:
    builtins = {p.builtin_key: p for p in preset_service.load_builtins()[0]}
    return to_graph(builtins[key].configuration, ref=key).model_dump(mode="json")


def linear(**configs: Any) -> dict[str, Any]:
    configs.setdefault("reranker", False)
    return linear_graph(**configs).model_dump(mode="json")


async def save(client: httpx.AsyncClient, headers: Headers, graph: dict[str, Any]) -> str:
    resp = await client.post(API, json={"name": "to export", **graph}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def export(client: httpx.AsyncClient, headers: Headers, graph: dict[str, Any]) -> Any:
    pipeline_id = await save(client, headers, graph)
    resp = await client.post(f"{API}/{pipeline_id}/export", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["files"]


def write(files: dict[str, str], root: Path) -> None:
    for path, content in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def python(folder: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    """This interpreter in `folder` with an environment holding only PATH and `env`."""
    return subprocess.run(
        [sys.executable, *args],
        cwd=folder,
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        timeout=180,
    )


def corpus(folder: Path) -> Path:
    documents = folder / "documents"
    documents.mkdir()
    for name in DOCUMENTS:
        shutil.copy(CORPUS / name, documents / name)
    return documents


# -- the exported project ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "graph",
    [
        pytest.param(linear(), id="default"),
        pytest.param(
            linear(chunker={"primary": "semantic"}, retriever={"primary": "ensemble"}),
            id="semantic-ensemble",
        ),
        pytest.param(
            linear(
                chunker={"primary": "contextual"},
                retriever={"primary": "hybrid", "augmentation": "multi_query"},
                reranker={"primary": "llm_listwise"},
            ),
            id="contextual-multi_query-llm_listwise",
        ),
        pytest.param(preset("balanced-qa"), id="balanced-qa"),
        pytest.param(preset("academic-research"), id="academic-research"),
    ],
)
async def test_exported_project_ingests_and_answers(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    tmp_path: Path,
    graph: dict[str, Any],
) -> None:
    files = await export(client, await signup(), graph)
    project = tmp_path / "project"
    write(files, project)
    for path in project.rglob("*.py"):
        py_compile.compile(str(path), cfile=str(tmp_path / "compiled.pyc"), doraise=True)
    corpus(project)
    index = str(tmp_path / "index")

    ingest = python(project, "-c", RUN_APP, "ingest", "documents", RAG_INDEX_DIR=index)
    assert ingest.returncode == 0, ingest.stdout + ingest.stderr
    for name in DOCUMENTS:
        assert f"ingested {name}" in ingest.stdout
    query = python(project, "-c", RUN_APP, "query", QUESTION, RAG_INDEX_DIR=index)
    assert query.returncode == 0, query.stdout + query.stderr
    answer, _, rest = query.stdout.partition("\nSources:\n")
    assert answer.strip()
    assert rest.startswith("[1] ")
    assert "Provider: fake (offline extractive answer, no language model)" in rest
    assert "Status: ok" in rest


# What a client of the exported API sees. Run inside the exported project, `retrivex` blocked.
DRIVER = """
import asyncio, json, os, sys
sys.modules["retrivex"] = None
sys.path.insert(0, ".")
import httpx
import app


async def main():
    out = {}
    transport = httpx.ASGITransport(app=app.api)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as http:
        text = b"Backups are retained for thirty five days."
        files = {"file": ('../../my "notes".txt', text)}
        question = {"question": "How long are backups retained?"}

        async def record(name, response):
            out[name] = [response.status_code, response.json()]

        await record("health", await http.get("/health"))
        await record("empty", await http.post("/query", json=question))
        await record("off", await http.post("/ingest", files=files))
        os.environ["APP_API_KEY"] = "secret-key"
        right = {"X-API-Key": "secret-key"}
        wrong = {"X-API-Key": "other"}
        await record("no_key", await http.post("/ingest", files=files))
        await record("wrong_key", await http.post("/ingest", files=files, headers=wrong))
        await record("ingest", await http.post("/ingest", files=files, headers=right))
        big = {"file": ("big.txt", b"a" * (21 * 1024 * 1024))}
        await record("too_large", await http.post("/ingest", files=big, headers=right))
        await record("query_no_key", await http.post("/query", json=question))
        await record("query", await http.post("/query", json=question, headers=right))
        long = {"question": "a" * 2001}
        await record("long", await http.post("/query", json=long, headers=right))
        extra = {**question, "top_k": 51}
        await record("top_k", await http.post("/query", json=extra, headers=right))
    print(json.dumps(out))


asyncio.run(main())
"""


async def test_exported_http_api(client: httpx.AsyncClient, signup, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    project = tmp_path / "project"
    write(await export(client, await signup(), linear()), project)
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER, encoding="utf-8")
    run = python(project, str(driver), RAG_INDEX_DIR=str(tmp_path / "index"))
    assert run.returncode == 0, run.stderr[-3000:]
    out = json.loads(run.stdout.splitlines()[-1])

    statuses = {name: status for name, (status, _) in out.items()}
    assert statuses == {
        "health": 200,
        "empty": 409,
        "off": 503,
        "no_key": 401,
        "wrong_key": 401,
        "ingest": 200,
        "too_large": 413,
        "query_no_key": 401,
        "query": 200,
        "long": 422,
        "top_k": 422,
    }, out
    assert "ingest" in out["empty"][1]["detail"]
    [ingested] = out["ingest"][1]["ingested"]
    assert "notes" in ingested["name"] and "/" not in ingested["name"]
    answer = out["query"][1]
    assert answer["provider"] == "fake" and answer["status"] == "ok"
    assert "thirty five" in answer["answer"]
    assert answer["sources"][0]["document"] == ingested["name"]
    assert "secret-key" not in run.stderr


# -- the exported answer against the server's ----------------------------------------------------

PARITY = {
    "hybrid-bm25": linear(reranker={"primary": "bm25"}),
    "semantic": linear(retriever={"primary": "semantic"}),
    "mmr": linear(retriever={"primary": "mmr"}),
    "ensemble": linear(retriever={"primary": "ensemble"}),
    "multi_query": linear(retriever={"primary": "multi_query"}),
    "nested-reranker": linear(
        reranker={
            "primary": "lost_in_middle",
            "parameters": {
                "pre_reranker": {"method": "contextual", "parameters": {"base": "bm25"}}
            },
        }
    ),
}
PARITY_QUESTIONS = (
    QUESTION,
    "Which port does the Acme Vector Store server listen on by default?",
    "What does the retry decorator do when all attempts fail?",
)

# Ingests the folder named first (if any) and answers the questions that follow.
ASK = """
import asyncio, json, sys
sys.modules["retrivex"] = None
sys.path.insert(0, ".")
from pathlib import Path
import app


async def main():
    if sys.argv[1]:
        report = await app.ingest_files(app.find_files(Path(sys.argv[1]))[0])
        assert not report["failed"] and not report["skipped"], report
    print(json.dumps([await app.answer(question) for question in sys.argv[2:]]))


asyncio.run(main())
"""


class StoredInMemory:
    """The server's search over its stored chunks, done by the memory backend instead of
    PostgreSQL. Equal scores are ordered by the ids the exported app would give the chunks, so
    that the two can be compared; the server's own ids are random."""

    def __init__(self, session: Any, project_id: uuid.UUID, model_id: str, dim: int) -> None:
        self.session, self.project_id, self.model_id = session, project_id, model_id
        self.memory: MemorySearchBackend | None = None
        self.theirs: dict[uuid.UUID, uuid.UUID] = {}  # id in the export -> id on the server

    async def load(self) -> MemorySearchBackend:
        if self.memory is None:
            rows = await self.session.execute(
                sql(
                    "SELECT c.id, c.document_id, c.chunk_index, c.text, c.start_char, c.end_char, "
                    "c.embed_text, c.metadata AS meta, d.file_type, d.original_filename AS name, "
                    "d.extracted_text AS body, e.embedding::text AS vector FROM chunks c "
                    "JOIN documents d ON d.id = c.document_id "
                    "JOIN chunk_embeddings e ON e.chunk_id = c.id AND e.model_id = :model "
                    "WHERE c.project_id = :project"
                ),
                {"model": self.model_id, "project": self.project_id},
            )
            chunks, texts = [], {}
            for row in rows:
                document = uuid.uuid5(uuid.NAMESPACE_URL, row.name)
                chunk = uuid.uuid5(document, str(row.chunk_index))
                self.theirs |= {document: row.document_id, chunk: row.id}
                texts[document] = row.body
                chunks.append(
                    MemoryChunk(
                        chunk_id=chunk,
                        project_id=self.project_id,
                        document_id=document,
                        chunk_index=row.chunk_index,
                        text=row.text,
                        start_char=row.start_char,
                        end_char=row.end_char,
                        vector=json.loads(row.vector),
                        embed_text=row.embed_text,
                        metadata=row.meta,
                        file_type=row.file_type,
                    )
                )
            self.memory = MemorySearchBackend(chunks, self.project_id, documents=texts)
        return self.memory

    def server_side(self, found: list[Any]) -> list[Any]:
        return [
            c.with_(
                chunk_id=self.theirs[c.chunk_id],
                document_id=self.theirs[c.document_id],
                position=(c.chunk_id, 0),
            )
            for c in found
        ]

    def export_side(self, filters: RetrievalFilters | None) -> RetrievalFilters | None:
        """A run filters by the server's document ids."""
        if filters is None or filters.document_ids is None:
            return filters
        ours = {server: export for export, server in self.theirs.items()}
        return replace(filters, document_ids=tuple(ours[i] for i in filters.document_ids))

    async def vector_search(
        self,
        vector: Any,
        k: int,
        filters: RetrievalFilters | None = None,
        **kwargs: Any,
    ) -> list[Any]:
        memory = await self.load()
        found = await memory.vector_search(vector, k, self.export_side(filters), **kwargs)
        return self.server_side(found)

    async def keyword_search(
        self, query: str, k: int, filters: RetrievalFilters | None = None
    ) -> list[Any]:
        memory = await self.load()
        return self.server_side(await memory.keyword_search(query, k, self.export_side(filters)))


async def test_exported_app_answers_as_the_server_does(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    app: FastAPI,
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same graph, files and questions: the same passages and the same answer text."""
    monkeypatch.setattr(query_service, "PgSearchBackend", StoredInMemory)
    headers = await signup()
    worker = make_worker(app, settings)
    project_id = await make_project(client, headers, worker, chunk=False)
    documents = tmp_path / "documents"
    documents.mkdir()
    for path in CORPUS.iterdir():
        if path.name != "manifest.json":
            shutil.copy(path, documents / path.name)

    to_ingest = str(documents)  # once: the graphs share chunker and embedder, so also the index
    for name, graph in PARITY.items():
        resp = await client.post(
            API, json={"name": name, "project_id": project_id, **graph}, headers=headers
        )
        assert resp.status_code == 201, resp.text
        url = f"{API}/{resp.json()['id']}"
        exported = await client.post(f"{url}/export", headers=headers)
        write(exported.json()["files"], tmp_path / name)
        run = python(
            tmp_path / name,
            "-c",
            ASK,
            to_ingest,
            *PARITY_QUESTIONS,
            RAG_INDEX_DIR=str(tmp_path / "index"),
        )
        assert run.returncode == 0, run.stderr[-3000:]
        to_ingest = ""
        answers = json.loads(run.stdout.splitlines()[-1])

        for question, answer in zip(PARITY_QUESTIONS, answers, strict=True):
            started = await client.post(f"{url}/runs", json={"query": question}, headers=headers)
            assert started.status_code == 202, started.text
            await worker.run_until_idle()
            done = await client.get(f"{url}/runs/{started.json()['run_id']}", headers=headers)
            record = done.json()
            assert record["status"] == "completed", record["error"]
            states = {state["type"]: state for state in record["node_states"].values()}
            last = states.get("reranker") or states["retriever"]
            served = [(r["filename"], r["preview"]) for r in last["output"]["results"]]
            sources = [(s["document"], preview(s["text"])) for s in answer["sources"]]
            assert sources and sources == served[: len(sources)], (name, question)
            assert len(sources) == min(len(served), 5), (name, question)
            assert answer["answer"] == record["output"]["answers"][0]["text"], (name, question)


# -- the routes ----------------------------------------------------------------------------------


async def test_zip_and_docker_routes_serve_the_same_project(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    tmp_path: Path,
) -> None:
    headers = await signup()
    pipeline_id = await save(client, headers, linear())
    url = f"{API}/{pipeline_id}/export"
    files = (await client.post(url, headers=headers)).json()["files"]

    first = await client.post(f"{url}.zip", headers=headers)
    assert first.status_code == 200, first.text
    assert first.headers["content-type"] == "application/zip"
    assert first.headers["content-disposition"] == 'attachment; filename="rag-pipeline.zip"'
    assert first.content == (await client.post(f"{url}.zip", headers=headers)).content
    with zipfile.ZipFile(io.BytesIO(first.content)) as archive:
        assert {n: archive.read(n).decode() for n in archive.namelist()} == files

    docker = (await client.post(f"{url}/docker", headers=headers)).json()["files"]
    assert docker == {name: files[name] for name in ("Dockerfile", "compose.yaml", ".env.example")}

    write(docker, tmp_path)
    check_compose(tmp_path / "compose.yaml")


def check_compose(path: Path) -> None:
    """`docker compose config` reads the file without building or starting anything."""
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed: compose.yaml was not checked")
    config = subprocess.run(
        ["docker", "compose", "-f", str(path), "config"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert config.returncode == 0, config.stderr
    assert "127.0.0.1" in config.stdout


async def test_only_the_owner_can_export(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    pipeline_id = await save(client, await signup("owner@example.com"), linear())
    other = await signup("other@example.com")
    for suffix in ("export", "export.zip", "export/docker"):
        url = f"{API}/{pipeline_id}/{suffix}"
        assert (await client.post(url)).status_code == 401, suffix
        for target in (url, f"{API}/{uuid.uuid4()}/{suffix}"):
            resp = await client.post(target, headers=other)
            assert resp.status_code == 404, (suffix, resp.text)
            assert resp.json()["error"]["details"]["resource"] == "pipeline"


def branched() -> dict[str, Any]:
    graph = linear()
    graph["nodes"].append({"id": "generator-2", "type": "generator"})
    graph["edges"].append({"source": "retriever-1", "target": "generator-2"})
    return graph


@pytest.mark.parametrize(
    ("graph", "code"),
    [
        (branched(), "branched"),
        ({"nodes": [], "edges": []}, "missing_node"),
        (linear(retriever={"primary": "self_query"}), "technique_unavailable"),
        (linear(embedder={"model": "no-such-model"}), "unknown_model"),
        (linear(reranker={"primary": "cohere"}), "technique_unavailable"),
    ],
    ids=["branched", "empty", "unavailable", "unknown-model", "deferred"],
)
async def test_refuses_a_pipeline_that_cannot_become_an_app(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    graph: dict[str, Any],
    code: str,
) -> None:
    headers = await signup()
    pipeline_id = await save(client, headers, graph)
    for suffix in ("export", "export.zip", "export/docker"):
        resp = await client.post(f"{API}/{pipeline_id}/{suffix}", headers=headers)
        assert resp.status_code == 422, (suffix, resp.text)
        details = resp.json()["error"]["details"]
        assert (details["reason"], details["code"]) == ("export_unsupported", code)


async def test_exports_what_this_server_cannot_run_and_no_secret(database_url: str) -> None:
    """No key for the embedder, no `local` extra for the reranker: the app has its own. None of
    the server's secrets is in any file."""
    secrets = {
        "llm_api_key": "sentinel-llm",
        "llm_base_url": "http://sentinel-base.invalid/v1",
        "secret_key": "sentinel-signing-" + "x" * 40,
        "COHERE_API_KEY": "sentinel-cohere",
        "OPENAI_API_KEY": None,
    }
    app = create_app(
        Settings(database_url=database_url, environment="test", llm_provider="fake", **secrets)
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        credentials = {"email": "a@example.com", "password": "password-123"}
        await client.post("/api/v1/auth/register", json=credentials)
        token = (await client.post("/api/v1/auth/login", json=credentials)).json()["access_token"]
        client.cookies.clear()
        graph = linear(
            embedder={"model": "text-embedding-3-small"},
            reranker={"primary": "cross_encoder"},
            generator={"model": "a-model-not-enabled-here"},
        )
        files = await export(client, {"Authorization": f"Bearer {token}"}, graph)
    await app.state.engine.dispose()
    assert "sentence-transformers" in files["requirements.txt"]
    for path, content in files.items():
        assert "sentinel" not in content and database_url not in content, path
