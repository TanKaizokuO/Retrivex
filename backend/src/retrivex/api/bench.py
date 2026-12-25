"""Benchmark runs and the public benchmark summary (X-BEN-03).

`POST /projects/{id}/benchmarks` queues `benchmark.run` (a sweep over the project's ready documents
and a dataset). `GET /bench/summary` is public: it serves the latest committed
`bench/results/default/results.json` for the landing page. `GET /bench/report` is public too: it
serves every committed result document beside it (`bench.committed`).
"""

import json
import uuid
from pathlib import Path
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select

from retrivex.auth.deps import CurrentUser, DbSession, current_user, owned_or_404
from retrivex.bench import committed, report
from retrivex.config import Settings
from retrivex.db.models.dataset import TestDataset
from retrivex.db.models.evaluation import Evaluation
from retrivex.db.models.project import Project
from retrivex.errors import AppError, ErrorCode
from retrivex.ratelimit import limit_model_calls
from retrivex.schemas.bench_report import BenchReportOut
from retrivex.schemas.common import Page
from retrivex.schemas.evaluations import (
    BenchConfigSummary,
    BenchmarkCreate,
    BenchmarkOut,
    BenchmarkSummaryOut,
    BenchSummaryOut,
)
from retrivex.services import evaluation_runs

REPO_ROOT = Path(__file__).resolve().parents[4]
RESULTS_FILE = "results.json"

router = APIRouter(tags=["benchmarks"])  # the summary is public; the run routes add auth
authed = APIRouter(tags=["benchmarks"], dependencies=[Depends(current_user)])


def _summary_out(run: Evaluation) -> BenchmarkSummaryOut:
    return BenchmarkSummaryOut.model_validate(run)


def _marked(results: dict[str, Any] | None) -> dict[str, Any] | None:
    """A run's results document with `stub_llm` on every cell."""
    if not results or "configs" not in results:
        return results
    llm = (results.get("environment") or {}).get("llm_provider")
    cells = [{**c, "stub_llm": committed.stub_llm(c, llm)} for c in results["configs"]]
    return {**results, "configs": cells}


def _out(run: Evaluation) -> BenchmarkOut:
    return BenchmarkOut(
        **_summary_out(run).model_dump(),
        sweep=dict(run.config.get("sweep", {})),
        results=_marked(run.benchmark_results),
    )


async def _benchmark_or_404(
    session: DbSession, user: CurrentUser, benchmark_id: uuid.UUID
) -> Evaluation:
    run = await owned_or_404(session, Evaluation, benchmark_id, user, resource="benchmark")
    if run.kind != "benchmark":
        raise AppError(
            ErrorCode.NOT_FOUND,
            "Benchmark not found",
            details={"resource": "benchmark", "id": str(benchmark_id)},
        )
    return run


@authed.post(
    "/projects/{project_id}/benchmarks",
    response_model=BenchmarkSummaryOut,
    status_code=202,
    dependencies=[Depends(limit_model_calls)],
)
async def create_benchmark(
    project_id: uuid.UUID,
    body: BenchmarkCreate,
    request: Request,
    user: CurrentUser,
    session: DbSession,
) -> BenchmarkSummaryOut:
    """Queue `benchmark.run`. The 202 body is the `pending` record (with its `job_id`); the results
    document appears in `GET /benchmarks/{id}` when it completes. A dataset whose evidence is not
    in the project's documents is a 400 here."""
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    dataset = await owned_or_404(session, TestDataset, body.dataset_id, user, resource="dataset")
    spec = body.sweep or evaluation_runs.default_sweep()
    calls = evaluation_runs.benchmark_calls(request.app.state.settings, spec, len(dataset.items))
    await request.app.state.usage.require(user.id, calls)
    run = await evaluation_runs.enqueue_benchmark(
        session, request.app.state.settings, user, project, dataset, body
    )
    return _summary_out(run)


@authed.get("/projects/{project_id}/benchmarks", response_model=Page[BenchmarkSummaryOut])
async def list_benchmarks(
    project_id: uuid.UUID,
    user: CurrentUser,
    session: DbSession,
    page: Annotated[int, Query(ge=1)] = 1,
    per_page: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[BenchmarkSummaryOut]:
    await owned_or_404(session, Project, project_id, user, resource="project")
    conditions = [
        Evaluation.owner_id == user.id,
        Evaluation.project_id == project_id,
        Evaluation.kind == "benchmark",
    ]
    total = (
        await session.execute(select(func.count()).select_from(Evaluation).where(*conditions))
    ).scalar_one()
    rows = (
        await session.execute(
            select(Evaluation)
            .where(*conditions)
            .order_by(Evaluation.created_at.desc(), Evaluation.id)
            .limit(per_page)
            .offset((page - 1) * per_page)
        )
    ).scalars()
    return Page[BenchmarkSummaryOut](
        items=[_summary_out(r) for r in rows], total=total, page=page, per_page=per_page
    )


@authed.get("/benchmarks/{benchmark_id}", response_model=BenchmarkOut)
async def get_benchmark(
    benchmark_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> BenchmarkOut:
    return _out(await _benchmark_or_404(session, user, benchmark_id))


def _cell(config: dict[str, Any], llm_provider: str | None) -> BenchConfigSummary:
    return BenchConfigSummary(
        id=config["id"],
        label=config["label"],
        status=config["status"],
        metrics=config.get("metrics", {}),
        latency_ms=config.get("latency_ms", {}),
        cost=config.get("cost", {}),
        stub_llm=committed.stub_llm(config, llm_provider),
    )


def results_path(settings: Settings) -> Path:
    base = Path(settings.bench_results_dir) if settings.bench_results_dir else None
    return (base or REPO_ROOT / "bench" / "results" / "default") / RESULTS_FILE


def summarise(document: dict[str, Any]) -> BenchSummaryOut:
    configs: list[dict[str, Any]] = document["configs"]
    ranked = report.ranked(configs)
    llm = document["environment"].get("llm_provider")
    return BenchSummaryOut(
        name=document["name"],
        environment=document["environment"],
        cells=len(configs),
        failed_cells=sum(1 for c in configs if c["status"] != "ok"),
        best=_cell(ranked[0], llm) if ranked else None,
        pareto_front=[c["id"] for c in report.pareto_front(configs)],
        configs=[_cell(c, llm) for c in ranked]
        + [_cell(c, llm) for c in configs if c["status"] != "ok"],
    )


@router.get("/bench/summary", response_model=BenchSummaryOut)
async def bench_summary(request: Request) -> BenchSummaryOut:
    """The latest committed benchmark results (public). 404 when none are committed. The labels
    are agent-curated (`environment.label_source`) and the providers are listed in `environment`."""
    settings: Settings = request.app.state.settings
    path = results_path(settings)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "No benchmark results have been committed yet",
            details={"resource": "bench_summary"},
        ) from exc
    except (OSError, ValueError) as exc:
        raise AppError(
            ErrorCode.INTERNAL_ERROR, "The committed benchmark results cannot be read"
        ) from exc
    return summarise(document)


@router.get("/bench/report", response_model=BenchReportOut)
async def bench_report(request: Request) -> BenchReportOut:
    """Every committed result (public): sweeps, recommender calibrations, contextual A/B, backend
    parity and the held-out test, each with its embedder, providers and label source. 404 when
    nothing is committed; a file that cannot be read is named in `unreadable`."""
    settings: Settings = request.app.state.settings
    root = results_path(settings).parent.parent
    documents = await anyio.to_thread.run_sync(committed.load_committed, root)
    if not documents:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "No benchmark results have been committed yet",
            details={"resource": "bench_report"},
        )
    report_data = await anyio.to_thread.run_sync(committed.build_report, documents)
    return BenchReportOut.model_validate(report_data)
