"""Analysis endpoints: one file, a corpus (ZIP entries one by one), a project (inline and job), the
profiler, ownership and cleanup.

covers: F-ANL-02, F-ANL-03, F-ANL-04, F-ANL-05, F-SUG-01, F-SUG-02
"""

import io
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

import evalkit
from retrivex import compute
from retrivex.chunking import implemented_methods
from retrivex.config import Settings
from retrivex.db.models.project import Project
from retrivex.jobs.worker import Worker
from retrivex.main import create_app

A = "/api/v1/analyze"
P = "/api/v1/projects"
CORPUS = evalkit.CORPUS


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return evalkit.make_settings(database_url, tmp_path / "uploads")


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def worker(app: FastAPI, settings: Settings) -> Worker:
    return evalkit.make_worker(app, settings)


@pytest.fixture
async def headers(signup) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return await signup()


def sample(name: str) -> tuple[str, bytes]:
    return name, (CORPUS / name).read_bytes()


def leftovers(settings: Settings) -> list[Path]:
    root = Path(settings.upload_dir)
    return [p for p in root.rglob("*") if p.is_file()] if root.exists() else []


async def post_file(
    client: httpx.AsyncClient, headers: dict[str, str], name: str, **params: str
) -> httpx.Response:
    return await client.post(A, files={"file": sample(name)}, params=params, headers=headers)


async def test_single_file_sample_results(
    client: httpx.AsyncClient, headers: dict[str, str], settings: Settings
) -> None:
    code = await post_file(client, headers, "retry_utils.py")
    assert code.status_code == 200, code.text
    body = code.json()
    for key in (
        "document_type", "confidence_score", "reasoning", "recommended_config",
        "content_signals", "structure", "density", "pipeline_recommendation",
    ):  # fmt: skip
        assert body[key] is not None, key
    assert body["recommended_config"]["chunking_method"] == "code_aware"
    assert body["document_type"] == "code"
    assert len(body["content_signals"]) == 20

    guide = (await post_file(client, headers, "acme_vector_store_guide.md")).json()
    # The recommender's pick, not the plain decision's (heading_based): one chunk size per result.
    picked = guide["pipeline_recommendation"]["stages"]["chunking"]["primary"]["params"]
    assert guide["recommended_config"]["chunking_method"] == picked["method"] == "recursive"
    assert guide["recommended_config"]["chunk_size"] == picked["chunk_size"]

    pdf = (await post_file(client, headers, "incident_report.pdf")).json()
    assert pdf["content_signals"]["code_ratio"] < 0.3
    assert pdf["recommended_config"]["chunking_method"] != "code_aware"

    for name in sorted(CORPUS.iterdir()):
        if name.suffix != ".json":
            got = (await post_file(client, headers, name.name)).json()
            assert got["recommended_config"]["chunking_method"] in implemented_methods()
    assert leftovers(settings) == []  # nothing stays on disk


async def test_single_file_errors(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("a.txt", "hello")
    zipped = await client.post(A, files={"file": ("x.zip", buffer.getvalue())}, headers=headers)
    assert zipped.status_code == 400
    assert zipped.json()["error"]["details"]["reason"] == "zip_not_supported"

    legacy = await client.post(A, files={"file": ("old.doc", b"x")}, headers=headers)
    assert legacy.status_code == 415

    blank = await client.post(A, files={"file": ("blank.txt", b"   \n")}, headers=headers)
    assert blank.status_code == 422
    assert blank.json()["error"]["details"]["reason"] == "no_text"

    bad = await post_file(client, headers, "retry_utils.py", priority="fast")
    assert bad.status_code == 422
    unauth = await client.post(A, files={"file": sample("faq.txt")})
    assert unauth.status_code == 401


async def test_corpus_with_zip_entries(
    client: httpx.AsyncClient, headers: dict[str, str], settings: Settings
) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("docs/guide.md", (CORPUS / "acme_vector_store_guide.md").read_text())
        zf.writestr("docs/util.py", (CORPUS / "retry_utils.py").read_text())
        zf.writestr("__MACOSX/._guide.md", "junk")
        zf.writestr("empty.txt", "  \n")
    resp = await client.post(
        f"{A}/corpus",
        files=[("files", sample("faq.txt")), ("files", ("bundle.zip", buffer.getvalue()))],
        params={"priority": "cost", "budget": "free"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "partial"
    by_name = {f["filename"]: f for f in body["files"]}
    assert by_name["faq.txt"]["status"] == "ok"
    assert (
        by_name["bundle.zip/docs/util.py"]["recommended_config"]["chunking_method"] == "code_aware"
    )
    assert by_name["bundle.zip/empty.txt"]["status"] == "failed"
    assert by_name["bundle.zip/__MACOSX/._guide.md"]["status"] == "failed"
    assert body["analyzed_count"] == 3
    assert body["pipeline_recommendation"]["status"] == "ok"
    assert set(body["pipeline_recommendation"]["stages"]) == {
        "chunking", "retrieval", "reranking", "embedding",
    }  # fmt: skip
    assert body["pipeline_recommendation"]["budget"] == "free"
    assert body["pipeline_recommendation"]["priority"] == "cost"
    assert body["corpus_size"] == "small"
    assert len(body["content_signals"]) == 20
    again = await client.post(
        f"{A}/corpus",
        files=[("files", sample("faq.txt")), ("files", ("bundle.zip", buffer.getvalue()))],
        params={"priority": "cost", "budget": "free"},
        headers=headers,
    )
    assert again.json()["corpus_fingerprint"] == body["corpus_fingerprint"]
    assert leftovers(settings) == []


async def test_corpus_all_failed(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    resp = await client.post(
        f"{A}/corpus",
        files=[("files", ("a.txt", b"  ")), ("files", ("b.doc", b"x"))],
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "failed"
    assert body["analyzed_count"] == 0
    assert body["document_type"] is None
    assert [f["status"] for f in body["files"]] == ["failed", "failed"]
    assert "Legacy .doc" in body["files"][1]["error"]


async def test_corpus_bad_zip(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    resp = await client.post(
        f"{A}/corpus", files=[("files", ("bad.zip", b"PK\x03\x04 not a zip"))], headers=headers
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["details"]["reason"] == "invalid_zip"


async def small_project(
    client: httpx.AsyncClient, headers: dict[str, str], worker: Worker, names: list[str]
) -> str:
    pid = (await client.post(P, json={"name": "small"}, headers=headers)).json()["id"]
    for name in names:
        resp = await client.post(
            f"{P}/{pid}/documents", files={"file": sample(name)}, headers=headers
        )
        assert resp.status_code == 201, resp.text
    await worker.run_until_idle()
    return str(pid)


async def test_project_analysis_inline_and_persisted(
    client: httpx.AsyncClient, headers: dict[str, str], worker: Worker, app: FastAPI
) -> None:
    pid = await small_project(client, headers, worker, ["retry_utils.py", "faq.txt"])
    resp = await client.post(
        f"{P}/{pid}/analyze", params={"priority": "speed", "budget": "free"}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ok"
    assert body["project_id"] == pid
    assert body["file_count"] == 2
    assert body["pipeline_recommendation"]["priority"] == "speed"
    assert body["pipeline_recommendation"]["budget"] == "free"
    assert {f["filename"] for f in body["files"]} == {"retry_utils.py", "faq.txt"}

    async with app.state.sessionmaker() as session:
        project = (await session.execute(select(Project))).scalar_one()
        stored = project.analysis_result
        assert stored is not None
        assert stored["corpus_fingerprint"] == body["corpus_fingerprint"]
        assert stored["document_type"] == body["document_type"]
        assert project.dominant_doc_type == body["document_type"]
    detail = (await client.get(f"{P}/{pid}", headers=headers)).json()
    assert detail["analysis_result"]["corpus_fingerprint"] == body["corpus_fingerprint"]


async def test_project_analysis_job_for_more_than_five_documents(
    client: httpx.AsyncClient, headers: dict[str, str], worker: Worker, app: FastAPI
) -> None:
    pid = await evalkit.make_project(client, headers, worker, chunk=False)
    resp = await client.post(f"{P}/{pid}/analyze", headers=headers)
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]
    await worker.run_until_idle()
    job = (await client.get(f"/api/v1/jobs/{job_id}", headers=headers)).json()
    assert job["status"] == "completed", job
    result: dict[str, Any] = job["result"]
    assert result["status"] == "ok"
    assert result["file_count"] == 9
    assert result["corpus_size"] == "small"
    assert {f["filename"] for f in result["files"]} >= {"retry_utils.py", "incident_report.pdf"}
    async with app.state.sessionmaker() as session:
        project = (await session.execute(select(Project))).scalar_one()
        assert project.analysis_result is not None
        assert project.analysis_result["analyzed_count"] == 9


async def test_project_analysis_failed_documents(
    client: httpx.AsyncClient, headers: dict[str, str], worker: Worker, app: FastAPI
) -> None:
    pid = (await client.post(P, json={"name": "blank"}, headers=headers)).json()["id"]
    await client.post(
        f"{P}/{pid}/documents", files={"file": ("blank.txt", b"  \n")}, headers=headers
    )
    await worker.run_until_idle()
    resp = await client.post(f"{P}/{pid}/analyze", headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "failed"
    async with app.state.sessionmaker() as session:
        project = (await session.execute(select(Project))).scalar_one()
        assert project.analysis_result is None  # a failed analysis does not overwrite


async def test_project_analysis_errors(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    signup,  # type: ignore[no-untyped-def]
) -> None:
    pid = (await client.post(P, json={"name": "empty"}, headers=headers)).json()["id"]
    empty = await client.post(f"{P}/{pid}/analyze", headers=headers)
    assert empty.status_code == 400
    assert empty.json()["error"]["details"]["reason"] == "no_documents"
    other = await signup("other@example.com")
    assert (await client.post(f"{P}/{pid}/analyze", headers=other)).status_code == 404
    assert (await client.post(f"{P}/{pid}/analyze")).status_code == 401


LARGE = ("A telescope gathers light from distant galaxies.\n\n" * 5_000).encode()


async def test_a_second_project_analysis_job_is_a_409(
    client: httpx.AsyncClient, headers: dict[str, str], worker: Worker
) -> None:
    pid = await evalkit.make_project(client, headers, worker, chunk=False)
    first = await client.post(f"{P}/{pid}/analyze", headers=headers)
    assert first.status_code == 202, first.text
    second = await client.post(f"{P}/{pid}/analyze", headers=headers)
    assert second.status_code == 409, second.text
    error = second.json()["error"]
    assert error["code"] == "ALREADY_EXISTS"
    assert error["details"] == {"resource": "job", "id": first.json()["job_id"]}
    await worker.run_until_idle()
    again = await client.post(f"{P}/{pid}/analyze", headers=headers)
    assert again.status_code == 202, again.text


async def test_a_large_text_is_analysed_like_a_small_one(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    assert len(LARGE) > compute.INLINE_MAX_CHARS
    resp = await client.post(A, files={"file": ("large.txt", LARGE)}, headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["content_signals"]["total_words"] > 30_000


async def test_a_text_over_the_analysis_limit_is_422(
    client: httpx.AsyncClient, headers: dict[str, str], settings: Settings
) -> None:
    settings.analysis_timeout_seconds = 0.01
    text = LARGE.decode()[: compute.INLINE_MAX_CHARS + 1]
    for resp in (
        await client.post(A, files={"file": ("large.txt", LARGE)}, headers=headers),
        await client.post("/api/v1/suggest/profile", json={"text": text}, headers=headers),
        await client.post("/api/v1/suggest/recommend", json={"text": text}, headers=headers),
    ):
        assert resp.status_code == 422, resp.text
        error = resp.json()["error"]
        assert error["code"] == "VALIDATION_ERROR"
        assert error["details"] == {"reason": "analysis_limit"}
        assert "took longer than" in error["message"]


async def test_a_project_with_too_much_text_is_refused_before_it_is_loaded(
    client: httpx.AsyncClient, headers: dict[str, str], worker: Worker, settings: Settings
) -> None:
    pid = (await client.post(P, json={"name": "big"}, headers=headers)).json()["id"]
    half = b"word " * 110_000  # two of them are over 1 MB of characters
    for name in ("a.txt", "b.txt"):
        await client.post(
            f"{P}/{pid}/documents", files={"file": (name, half + name.encode())}, headers=headers
        )
    await worker.run_until_idle()
    settings.analyze_max_text_mb = 1
    resp = await client.post(f"{P}/{pid}/analyze", headers=headers)
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["details"] == {"reason": "too_much_text"}


async def test_an_analysis_job_cancelled_while_computing_stores_nothing(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    worker: Worker,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = await evalkit.make_project(client, headers, worker, chunk=False)
    job_id = (await client.post(f"{P}/{pid}/analyze", headers=headers)).json()["job_id"]
    real = compute.analyze_corpus

    async def cancelled_meanwhile(*args: Any, **kwargs: Any) -> dict[str, Any]:
        result = await real(*args, **kwargs)
        resp = await client.post(f"/api/v1/jobs/{job_id}/cancel", headers=headers)
        assert resp.status_code == 200, resp.text
        assert result["status"] == "ok"
        return result

    monkeypatch.setattr(compute, "analyze_corpus", cancelled_meanwhile)
    await worker.run_until_idle()
    job = (await client.get(f"/api/v1/jobs/{job_id}", headers=headers)).json()
    assert job["status"] == "cancelled", job
    async with app.state.sessionmaker() as session:
        project = (await session.execute(select(Project))).scalar_one()
        assert project.analysis_result is None


async def test_profile_endpoint(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    url = "/api/v1/suggest/profile"
    ok = await client.post(url, json={"text": "Hello world. Hello again."}, headers=headers)
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert (body["total_words"], body["avg_sentence_length"], body["vocabulary_diversity"]) == (
        4, 2.0, 0.75,
    )  # fmt: skip
    assert body["doc_type"] == "general"
    assert body["doc_type_source"] == "default"

    typed = await client.post(url, json={"text": "x y z", "doc_type": "notes"}, headers=headers)
    assert typed.json()["doc_type"] == "notes"
    medical = await client.post(
        url, json={"text": "patient diagnosis treatment plan"}, headers=headers
    )
    assert medical.json()["doc_type"] == "medical"

    assert (await client.post(url, json={"text": ""}, headers=headers)).status_code == 422
    big = await client.post(url, json={"text": "a" * 500_001}, headers=headers)
    assert big.status_code == 422
    extra = await client.post(url, json={"text": "a", "nope": 1}, headers=headers)
    assert extra.status_code == 422
    assert (await client.post(url, json={"text": "a"})).status_code == 401
