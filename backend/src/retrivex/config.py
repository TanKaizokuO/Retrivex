"""Application settings. Every setting is read from `RETRIVEX_*` environment variables."""

import json
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

DEV_SECRET_PLACEHOLDER = "dev-insecure-secret-change-me-in-production"
MIN_PRODUCTION_SECRET_LENGTH = 16


class Settings(BaseSettings):
    """Typed settings; defaults mirror `.env.example`."""

    model_config = SettingsConfigDict(
        env_prefix="RETRIVEX_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    app_name: str = "Retrivex"
    environment: Literal["development", "test", "production"] = "development"
    debug: bool = False
    secret_key: SecretStr = SecretStr(DEV_SECRET_PLACEHOLDER)
    database_url: str = "postgresql+asyncpg://retrivex:retrivex@localhost:54329/retrivex"
    test_database_url: str | None = None
    upload_dir: str = "./uploads"
    bench_results_dir: str | None = None  # default: <repo>/bench/results/default
    max_upload_size_mb: int = Field(default=100, gt=0)
    zip_max_total_mb: int = Field(default=500, gt=0)
    zip_max_entries: int = Field(default=1000, gt=0)
    max_json_body_mb: int = Field(default=8, gt=0)  # every route that is not an upload
    # Caps on extracting one file in its child process (`ingest.isolated`).
    extraction_timeout_seconds: float = Field(default=120.0, gt=0)
    extraction_max_memory_mb: int = Field(default=1024, gt=0)  # on top of the interpreter
    extraction_max_output_mb: int = Field(default=20, gt=0)
    extraction_max_concurrency: int = Field(default=4, gt=0)  # children per server process
    # Caps on one /analyze request, over all its files.
    extraction_request_timeout_seconds: float = Field(default=300.0, gt=0)
    analyze_max_text_mb: int = Field(default=100, gt=0)
    # A benchmark keeps every chunk and vector in the worker: project text x chunkers x embedding
    # models, small chunks and large vectors counting more. Two at once need about 1.5 GB.
    benchmark_max_text_mb: int = Field(default=10, gt=0)
    # Large texts are analysed and chunked in a killable child process (`compute`). The defaults
    # allow `analyze_max_text_mb` of text, which took about 2 minutes and 1.5 GB when measured.
    analysis_timeout_seconds: float = Field(default=300.0, gt=0)
    chunking_timeout_seconds: float = Field(default=120.0, gt=0)
    # Semantic and contextual chunking call models, so they stay in a thread with this deadline.
    chunking_model_timeout_seconds: float = Field(default=1800.0, gt=0)
    compute_max_memory_mb: int = Field(default=2048, gt=0)  # on top of the interpreter
    compute_max_concurrency: int = Field(default=2, gt=0)  # children per server process
    compute_wait_seconds: float = Field(default=30.0, gt=0)  # a request's wait for one, then 429
    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:3000"]
    rate_limit_per_minute: int = Field(default=100, gt=0)
    # Paid model calls per user per UTC day, retries included; 0 refuses all of them. Offline
    # providers are free.
    daily_model_call_cap: int = Field(default=2000, ge=0)
    # Models a request may name besides `llm_model` / `default_embedding_model`.
    allowed_llm_models: Annotated[list[str], NoDecode] = []
    allowed_embedding_models: Annotated[list[str], NoDecode] = []
    allow_registration: bool = True
    # What one user may keep. Storage counts the files and their extracted text as stored.
    max_storage_mb_per_user: int = Field(default=2048, gt=0)
    max_documents_per_user: int = Field(default=5000, gt=0)
    max_datasets_per_user: int = Field(default=100, gt=0)
    max_concurrent_uploads_per_user: int = Field(default=2, gt=0)  # per server process
    # Request bodies: the longest pause while one is sent, and the longest time for the whole.
    body_idle_timeout_seconds: float = Field(default=30.0, gt=0)
    json_body_timeout_seconds: float = Field(default=30.0, gt=0)
    # As long as the web server allows a request (RETRIVEX_WEB_REQUEST_TIMEOUT_SECONDS).
    upload_body_timeout_seconds: float = Field(default=3600.0, gt=0)
    # The published demo password works in production only with this.
    allow_demo_credentials: bool = False
    # Unset: the session cookie is `Secure` in production only.
    cookie_secure: bool | None = None
    # Sign-in throttle (`auth.throttle`): logins per minute, registrations per hour.
    login_rate_limit_per_ip: int = Field(default=20, gt=0)
    login_rate_limit_per_email: int = Field(default=10, gt=0)
    register_rate_limit_per_ip_per_hour: int = Field(default=10, gt=0)
    password_hash_concurrency: int = Field(default=2, gt=0)  # Argon2 threads per process
    trusted_proxy: bool = False  # read X-Forwarded-For (only behind a proxy that sets it)
    run_worker: bool = True
    worker_concurrency: int = Field(default=2, gt=0)
    job_poll_interval_seconds: float = Field(default=1.0, gt=0)
    job_heartbeat_interval_seconds: float = Field(default=15.0, gt=0)
    job_stale_after_seconds: float = Field(default=60.0, gt=0)
    job_backoff_base_seconds: float = Field(default=2.0, ge=0)
    default_embedding_model: str = "retrivex-hash-384"
    llm_provider: Literal["auto", "fake", "openai_compat"] = "auto"
    llm_base_url: str | None = None
    llm_api_key: SecretStr | None = None
    llm_model: str = "gpt-4o-mini"
    openai_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("OPENAI_API_KEY", "RETRIVEX_OPENAI_API_KEY")
    )
    cohere_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("COHERE_API_KEY", "RETRIVEX_COHERE_API_KEY")
    )
    enable_nli: bool = False
    contextual_max_doc_chars: int = Field(default=24000, gt=0)
    seed_demo: bool = False  # the demo stack turns it on
    demo_password: SecretStr | None = None  # for the seeded account; unset: the published one
    seed_presets: bool = True  # builtin presets, at API startup
    db_pool_size: int = Field(default=5, gt=0)
    db_max_overflow: int = Field(default=10, ge=0)
    readiness_timeout_seconds: float = Field(default=3.0, gt=0)

    @field_validator(
        "cors_origins", "allowed_llm_models", "allowed_embedding_models", mode="before"
    )
    @classmethod
    def _split_origins(cls, value: object) -> object:
        """Accept a comma-separated string (or a JSON-style list)."""
        if isinstance(value, str):
            text = value.strip()
            if text.startswith("["):
                return _parse_json_list(text)
            return [item.strip() for item in text.split(",") if item.strip()]
        return value

    @field_validator(
        "llm_base_url",
        "llm_api_key",
        "test_database_url",
        "bench_results_dir",
        "cookie_secure",
        "demo_password",
        mode="before",
    )
    @classmethod
    def _empty_to_none(cls, value: object) -> object:
        """`.env.example` leaves optional values empty; treat them as unset."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("openai_api_key", "cohere_api_key", mode="before")
    @classmethod
    def _empty_key_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _require_secret_in_production(self) -> "Settings":
        if self.environment == "production":
            secret = self.secret_key.get_secret_value()
            if "change-me" in secret.lower() or len(secret) < MIN_PRODUCTION_SECRET_LENGTH:
                raise ValueError(
                    "RETRIVEX_SECRET_KEY must be set to a non-default value of at least "
                    f"{MIN_PRODUCTION_SECRET_LENGTH} characters when "
                    "RETRIVEX_ENVIRONMENT=production"
                )
            if "*" in self.cors_origins:  # credentials are allowed, so this admits every site
                raise ValueError(
                    "RETRIVEX_CORS_ORIGINS must list origins, not *, when "
                    "RETRIVEX_ENVIRONMENT=production"
                )
        return self


def _parse_json_list(text: str) -> list[str]:
    parsed = json.loads(text)
    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        raise ValueError("a list setting must be a list of strings")
    return parsed


@lru_cache
def get_settings() -> Settings:
    """Process-wide settings (cached)."""
    return Settings()
