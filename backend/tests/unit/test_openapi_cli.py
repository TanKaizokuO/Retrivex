"""`retrivex openapi` and the committed contract.

covers: X-CT-01
"""

import json
import os
import subprocess
import sys
from pathlib import Path

COMMITTED = Path(__file__).resolve().parents[3] / "frontend/src/lib/api/openapi.json"


def openapi(cwd: Path, *args: str, **env: str) -> bytes:
    """A fresh process: a set's order, settings and log lines differ between processes."""
    return subprocess.run(
        [sys.executable, "-c", "from retrivex.cli import app; app()", "openapi", *args],
        cwd=cwd,
        env={**os.environ, **env},
        capture_output=True,
        check=True,
        timeout=120,
    ).stdout


def test_the_document_is_pure_json_and_the_same_in_any_environment(tmp_path: Path) -> None:
    first = openapi(tmp_path, PYTHONHASHSEED="1")
    out = tmp_path / "made" / "openapi.json"
    # A paid provider with open registration makes building the app log a warning.
    openapi(
        tmp_path,
        "--out",
        str(out),
        PYTHONHASHSEED="2",
        RETRIVEX_APP_NAME="Other",
        RETRIVEX_LLM_API_KEY="k",
    )
    assert out.read_bytes() == first
    document = json.loads(first)
    assert document["info"]["title"] == "Retrivex"
    assert "/api/v1/projects/{project_id}" in document["paths"]


def test_the_committed_contract_is_current(tmp_path: Path) -> None:
    assert openapi(tmp_path) == COMMITTED.read_bytes(), "run `make contract-gen` and commit"
