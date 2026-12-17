# Build log

One entry per phase, appended by the builder (BUILD_PLAN.md 4.1 step 5).

## P00 — Scaffold, tooling, repo guides — DONE
- Features: none (infrastructure).
- Acceptance (all pass):
  - `make setup && make check`: ruff, ruff format --check, mypy, eslint, tsc, pytest (2 tests), vitest (2 tests) green.
  - `make db-up` then `docker compose -f compose.yaml -f compose.dev.yaml ps`: `retrivex-db-1` healthy on 127.0.0.1:54329.
  - `make test-int`: db up, `retrivex_test` created, pgvector image running; 0 integration tests exist yet (pytest exit 5 tolerated by the Makefile until P01 adds the first one).
  - `scripts/spec-slice.sh F-CHK-03` prints lines 851-860 (s3) and 4482-4486 (s10) plus the 8/9 grep hits.
  - `git log --oneline | wc -l` >= 1.
- Deviations/decisions:
  - create-next-app installed Next 16.5.3 / React 19.3.1 / Tailwind 4.3.3 / ESLint 10 / TypeScript 5 (plan said Next 15; per risk R5 we use what installs). Vitest 5.1.2, jsdom 31, Testing Library added. The frontend package is named `retrivex-frontend`.
  - Next generated `frontend/AGENTS.md` (Next-specific reading advice) and `frontend/README.md`; kept, referenced from root AGENTS.md. Its `.gitignore` is kept alongside the root one.
  - `pnpm-workspace.yaml` (generated, ignoredBuiltDependencies) kept.
  - `backend/pyproject.toml` uses hatchling; pytest `addopts` excludes `integration` and `local_models` by default (`pytest -m integration` overrides) and uses `--import-mode=importlib` so unit and integration test files may share names. `.venv` is under `backend/`.
  - `compose.yaml` has `name: retrivex` so the project name is stable; the db port is not published there.
  - `make test-int` tolerates pytest exit code 5 (no tests collected) only; any failure still fails.
  - `scripts/feature-coverage.sh` knows 214 IDs (202 spec IDs from section 2 table plus 12 X-* IDs from BUILD_PLAN 2.1); `STRICT=1` makes it exit non-zero. 0 covered at P00.
  - `docs/decisions.md` is section 5 copied verbatim under a short header.
  - vitest prints a harmless "ESM in CJS config" notice for `vitest.config.ts`; left as-is to match the planned file name.
- Follow-ups for later phases:
  - P01 adds the first integration test and the alembic setup; `retrivex_test` DB already exists in the dev container (named volume `retrivex_retrivex_pgdata`).
  - Dev DB container `retrivex-db-1` left running.
  - Later phases that add Dockerfiles must add `migrate`, `api`, `web` services to `compose.yaml`.

## P01 — Platform core: settings, error envelope, logging, DB, migrations, health — DONE
- Features: F-PRJ-10, F-PRJ-11, F-PRJ-12.
- Acceptance: `uv run pytest tests/unit/test_errors.py` pass; `make check` pass (17 backend unit tests, 2 frontend); `make test-int` pass (5 integration tests, none skipped: ready=ok, forced-DB-failure 503, migration at head with pgvector, root/docs, envelope 404); `uv run alembic upgrade head` on the dev DB gives `0001 (head)`.
- Deviations/decisions:
  - Readiness 503 body uses the health shape `{status:"degraded", version, environment, database:"disconnected"}` (spec F-PRJ-12), not the error envelope, so probes get a stable shape. Liveness returns `{status, version, environment}` (smoke test updated accordingly).
  - Root returns `{name, version, status:"online", docs}` (plan lists name/version/docs; `status` added per spec F-PRJ-10). Docs at `/api/docs`, `/api/redoc`, `/api/openapi.json`.
  - `create_app(settings=None)` builds the engine eagerly (connects lazily) and stores `settings`, `engine`, `sessionmaker` on `app.state`; `get_session` reads them. Tests build apps with explicit `Settings`.
  - Unhandled errors are caught by `RequestLoggingMiddleware` (so they get the request id header and CORS headers) and always return the generic 500 message regardless of debug; the traceback is logged with the request id. Validation errors drop `input`/`ctx` so request content is never echoed or logged. Access log records the path only, never the query string.
  - Request ids are 8 hex chars; an incoming `X-Request-ID` matching `[A-Za-z0-9._-]{1,64}` is honoured.
  - `SECRET_KEY` in production must differ from the dev placeholder and be >= 16 chars. `cors_origins` accepts a comma list or JSON list. Empty optional env values (as in `.env.example`) are treated as unset. `OPENAI_API_KEY`/`COHERE_API_KEY` are read unprefixed (prefixed also accepted).
  - Alembic: `alembic.ini` in `backend/`, async `env.py` takes the URL from `config.attributes["sqlalchemy_url"]` (tests) or `RETRIVEX_DATABASE_URL`; `0001_extensions` creates/drops `vector`. A `script.py.mako` template was added.
  - Makefile `test-int` no longer tolerates pytest exit 5 (P00 follow-up done).
  - No new dependencies.
- Follow-ups for later phases:
  - Integration conftest provides `database_url` (session, migrated), `app`, `client` fixtures and truncates all public tables except `alembic_version` per test; new phases reuse them.
  - Seeding of presets (F-PRE-01), `/static`, auth and rate limiting are out of scope here (later phases). Startup does not create schema; use `alembic upgrade head` (compose/entrypoint to run it in the deployment phase).
