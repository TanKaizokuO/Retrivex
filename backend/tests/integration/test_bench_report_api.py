"""`GET /bench/report` (public).

covers: X-BEN-03, X-BEN-04, X-BEN-05
"""

from pathlib import Path
from typing import Any

import httpx

from retrivex.config import Settings
from retrivex.main import create_app


async def test_the_report_serves_the_committed_results_without_signing_in(
    client: httpx.AsyncClient,
) -> None:
    client.cookies.clear()
    resp = await client.get("/api/v1/bench/report")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["unreadable"] == []
    assert body["sweeps"][0]["source"] == "default"
    assert body["calibrations"] and body["contextual"] and body["parity"]
    assert body["holdout_comparison"]["differences"]


async def _report(database_url: str, results_dir: Path) -> tuple[int, dict[str, Any]]:
    settings = Settings(
        database_url=database_url, environment="test", bench_results_dir=str(results_dir)
    )
    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        resp = await http.get("/api/v1/bench/report")
    await app.state.engine.dispose()
    return resp.status_code, resp.json()


async def test_the_report_is_404_when_nothing_is_committed(
    database_url: str, tmp_path: Path
) -> None:
    status, body = await _report(database_url, tmp_path / "root" / "default")
    assert status == 404 and body["error"]["code"] == "NOT_FOUND"


async def test_the_report_names_a_broken_file_by_its_directory_only(
    database_url: str, tmp_path: Path
) -> None:
    root = tmp_path / "root"
    (root / "default").mkdir(parents=True)
    (root / "default" / "results.json").write_text("{not json", encoding="utf-8")
    status, body = await _report(database_url, root / "default")
    assert status == 200 and body["unreadable"] == ["default"] and body["sweeps"] == []
