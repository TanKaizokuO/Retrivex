"""Settings and JSON log format. covers: F-PRJ-10, F-PRJ-11"""

import json
import logging

import pytest
from pydantic import ValidationError

from retrivex.config import DEV_SECRET_PLACEHOLDER, Settings
from retrivex.logging import JsonFormatter, get_request_id


def test_defaults_match_env_example() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.debug is False
    assert s.environment == "development"
    assert s.cors_origins == ["http://localhost:3000"]
    assert s.secret_key.get_secret_value() == DEV_SECRET_PLACEHOLDER
    assert s.max_upload_size_mb == 100
    assert s.default_embedding_model == "retrivex-hash-384"


def test_env_prefix_and_comma_separated_cors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RETRIVEX_DEBUG", "true")
    monkeypatch.setenv("RETRIVEX_CORS_ORIGINS", "http://a.test, http://b.test")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.debug is True
    assert s.cors_origins == ["http://a.test", "http://b.test"]


def test_empty_optional_values_are_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RETRIVEX_LLM_BASE_URL", "")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.llm_base_url is None
    assert s.openai_api_key is None


def test_production_requires_real_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RETRIVEX_ENVIRONMENT", "production")
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(_env_file=None)  # type: ignore[call-arg]
    monkeypatch.setenv("RETRIVEX_SECRET_KEY", "short")
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(_env_file=None)  # type: ignore[call-arg]
    monkeypatch.setenv("RETRIVEX_SECRET_KEY", "x" * 32)
    assert Settings(_env_file=None).environment == "production"  # type: ignore[call-arg]


def test_json_formatter_outputs_one_json_object() -> None:
    record = logging.LogRecord("retrivex.access", logging.INFO, __file__, 1, "done", None, None)
    record.request_id = "r1"
    record.status = 200
    line = JsonFormatter().format(record)
    data = json.loads(line)
    assert "\n" not in line
    assert data["request_id"] == "r1"
    assert data["status"] == 200
    assert data["level"] == "INFO"
    assert get_request_id() is None
