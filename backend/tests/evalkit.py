"""Shared setup for the evaluation and benchmark integration tests: a processed and chunked
project built from the sample corpus, a golden dataset and a worker that knows every job kind."""

import json
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI

from retrivex.analysis import service as analysis_service
from retrivex.config import Settings
from retrivex.ingest.processing import JOB_KIND as PROCESS_KIND
from retrivex.ingest.processing import process_document
from retrivex.jobs.worker import Worker
from retrivex.services import (
    ai_analyze,
    chunking_service,
    dataset_service,
    evaluation_runs,
    index_guard,
    pipeline_service,
    validate,
)

P = "/api/v1/projects"
ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "samples" / "corpus"
GOLDEN = ROOT / "samples" / "golden" / "acme.jsonl"
CHUNKING = {"method": "recursive", "chunk_size": 512, "overlap": 50}
ITEMS_USED = 8  # answerable golden items taken for a test dataset (plus one unanswerable)


def make_settings(database_url: str, upload_dir: Path) -> Settings:
    return Settings(
        database_url=database_url,
        environment="test",
        upload_dir=str(upload_dir),
        job_backoff_base_seconds=0,
        llm_provider="fake",
    )


def make_worker(app: FastAPI, settings: Settings) -> Worker:
    return Worker(
        app.state.sessionmaker,
        settings,
        handlers={
            PROCESS_KIND: process_document,
            chunking_service.JOB_KIND: chunking_service.run_project_chunking,
            analysis_service.JOB_KIND: analysis_service.analyze_project_job,
            evaluation_runs.EVALUATION_KIND: evaluation_runs.run_evaluation,
            evaluation_runs.BENCHMARK_KIND: evaluation_runs.run_benchmark,
            ai_analyze.JOB_KIND: ai_analyze.ai_analyze_project,
            validate.JOB_KIND: validate.validate_project_job,
            dataset_service.JOB_KIND: dataset_service.synthesize_dataset,
            index_guard.PIPELINE_RUN_KIND: pipeline_service.run_pipeline,
            index_guard.PIPELINE_EXECUTE_KIND: pipeline_service.execute_pipeline,
        },
    )


async def make_project(
    client: httpx.AsyncClient, headers: dict[str, str], worker: Worker, *, chunk: bool = True
) -> str:
    """A project holding the sample corpus, processed and (by default) chunked and embedded."""
    pid = (await client.post(P, json={"name": "sample"}, headers=headers)).json()["id"]
    files = sorted(p for p in CORPUS.iterdir() if p.name != "manifest.json")
    for path in files:
        resp = await client.post(
            f"{P}/{pid}/documents",
            files={"file": (path.name, path.read_bytes())},
            headers=headers,
        )
        assert resp.status_code == 201, resp.text
    assert await worker.run_until_idle() == len(files)
    if chunk:
        resp = await client.post(f"{P}/{pid}/chunk", json={"config": CHUNKING}, headers=headers)
        assert resp.status_code == 202, resp.text
        await worker.run_until_idle()
        job = (await client.get(f"/api/v1/jobs/{resp.json()['job_id']}", headers=headers)).json()
        assert job["status"] == "completed", job
    return str(pid)


def golden_lines(answerable: int = ITEMS_USED) -> list[dict[str, Any]]:
    """The first `answerable` answerable golden items and the first unanswerable one."""
    rows = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line.strip()]
    yes = [r for r in rows if r["evidence"]][:answerable]
    no = [r for r in rows if not r["evidence"]][:1]
    return [*yes, *no]


async def make_dataset(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    project_id: str | None,
    items: list[dict[str, Any]] | None = None,
) -> str:
    body: dict[str, Any] = {"name": "golden", "items": items or golden_lines()}
    if project_id is not None:
        body["project_id"] = project_id
    resp = await client.post("/api/v1/datasets", json=body, headers=headers)
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])
