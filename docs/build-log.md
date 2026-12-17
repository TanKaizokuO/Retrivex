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

## P02 — Auth, ownership, rate limiting, project CRUD — DONE
- Features: X-AUTH-01, X-RL-01, F-PRJ-01.
- Acceptance: `make check` pass (25 backend unit tests, 2 frontend); `make test-int` pass (24 integration tests, none skipped: auth register/login/me/logout with cookie and Bearer, 401 for unauthenticated and bad/expired tokens, 404 for other users' projects on GET/PATCH/DELETE, 101st call in a minute gives 429, pagination and order, invalid status/page/per_page give 422, status `paused` on PATCH gives 400, cascade on delete, CLI `create-user`); `alembic upgrade head` / `downgrade 0001` / `upgrade head` and `alembic check` (no model drift) pass on the dev DB.
- Deviations/decisions:
  - Rate-limit error code is `RATE_LIMIT_EXCEEDED` (the P01 envelope code from spec B.5); `details.reason` is `"rate_limited"` and a `Retry-After` header is sent. The plan's `rate_limited` is therefore a detail, not the top-level code.
  - `limit_model_calls` requires auth (depends on `current_user`) and reads `app.state.rate_limiter`, built in `create_app` from `RETRIVEX_RATE_LIMIT_PER_MINUTE`. The integration test attaches it to a probe route because no model-calling route exists yet.
  - Empty project names are rejected (422; the spec lists acceptance of "" as a gap). Names are whitespace-stripped. PATCH with an invalid `status` is 400 `BAD_REQUEST` (spec F-PRJ-01 AC3) while the list filter and pagination errors are 422 (plan). `name: null` on PATCH is 400.
  - Project detail returns `files: []` until documents exist (P05); the list/detail record has the spec fields, `corpus_config`/`analysis_result`/`content_profile` columns exist (detail also returns `corpus_config`).
  - List: `page` >= 1, `per_page` 1..100 (default 20), newest first by `updated_at` (id as tiebreak), index `(owner_id, updated_at DESC)`.
  - Auth: argon2id (argon2-cffi default), JWT HS256, 7 days, claims `sub, iat, exp, jti`; role and existence are read from the DB on every request, so removing a user revokes access. Bearer header wins over the cookie. Cookie is `Secure` only in production. Tokens are stateless: logout clears the cookie but a copied Bearer token stays valid until expiry. Login failures are uniform (same message for unknown email and wrong password, with a dummy-hash verify for timing). Register does not log in; login returns `{user, access_token, token_type}` and sets the cookie. Emails are lower-cased; validated by a simple regex (no `email-validator` dependency); password 8-128 chars. Registration disabled gives 403 `PERMISSION_DENIED`.
  - `owned_or_404(session, Model, id, user, resource=...)` has no admin bypass; admins get 404 on others' resources too. `require_admin`/`AdminUser` exist for preset seeding (P-later).
  - No updated_at DB trigger; the ORM sets `updated_at` (`onupdate`). Alembic `env.py` now imports `retrivex.db.models` so `alembic check` sees the models.
  - `DEV_SECRET_PLACEHOLDER` lengthened to `dev-insecure-secret-change-me-in-production` (43 bytes) so PyJWT stops warning about HS256 keys under 32 bytes; `.env.example` updated to match.
  - `test_migrations_applied` (P01) now compares against the Alembic script head instead of the literal `0001`. Integration conftest gained a `signup` fixture (returns Bearer headers).
  - No new dependencies (pyjwt, argon2-cffi were already in `pyproject.toml`).
- Follow-ups for later phases:
  - Later model-calling routes: add `dependencies=[Depends(limit_model_calls)]`. Later owned resources (documents, pipelines, ...) should carry `owner_id` or hang off a project, and be fetched via `owned_or_404`.
  - P05 must delete stored files on project delete and fill `files`, `total_files`, `total_chunks`, `dominant_doc_type`.
  - The first admin is created with `retrivex create-user --email ... --admin` (prompts for the password if omitted).

## P03 — Durable job queue and progress channel — DONE
- Features: X-JOB-01, F-PRJ-13.
- Acceptance: `make check` pass (28 backend unit tests, 2 frontend); `make test-int` pass (44 integration tests, none skipped; 20 new: no-op job completes, failing handler retries 3x and fails with its error text, exponential backoff scheduled, unknown kind fails without retry, stale job requeued (and failed when attempts are exhausted), lost lease cannot overwrite state, `SKIP LOCKED` gives concurrent claimers distinct jobs, future `run_after` not claimed, cancel queued and running (handler stops), finished job cancel is 400, other user's job is 404 on GET/cancel/events, list filters and scoping, lifespan worker runs a job, `retrivex worker --once`, SSE gives progress then `completed`, `failed` carries error, `cancelled` terminal event, SSE auth/ownership); `alembic upgrade head` on the dev DB gives `0003 (head)`.
- Deviations/decisions:
  - Handler signature is `async def h(ctx: JobContext) -> dict | None` with `ctx.set_progress(pct, msg)`, `ctx.is_cancelled()`, `await ctx.raise_if_cancelled()`. A returned dict becomes `jobs.result`. Registered with `@register("kind")` into the global `HANDLERS`; `Worker(sessionmaker, settings, handlers=...)` accepts an isolated registry (tests). A built-in `noop` handler exists for smoke tests.
  - All queue state changes are guarded by `status='running' AND locked_by=<worker>`, so a worker that lost its lease or was cancelled cannot overwrite the job. A cancel of a running job makes the handler stop at its next `raise_if_cancelled`; its late `complete` is ignored.
  - `attempts` is incremented at claim. Retry delay is `job_backoff_base_seconds * 2**(attempts-1)` (default 2 s: 2, 4 s). A retry resets progress to 0 and keeps the last error text. Unknown job kinds fail at once with no retry.
  - `requeue_stale` also fails (not requeues) a stale job that has no attempts left, so a job that kills its worker cannot loop forever. Called by the worker's maintenance loop at start and every `stale_after/2` s.
  - New settings (config only, not in `.env.example`): `job_poll_interval_seconds` (1.0), `job_heartbeat_interval_seconds` (15), `job_stale_after_seconds` (60), `job_backoff_base_seconds` (2).
  - `POST /jobs/{id}/cancel` is idempotent for cancelled jobs and returns 400 for completed/failed ones. `GET /jobs?status=` rejects unknown values with 400. `jobs.owner_id` is NOT NULL (system jobs must name a user, e.g. an admin). Added `JobAccepted {job_id}` schema in `schemas/jobs.py` for 202 responses.
  - SSE: events `progress` (on change of status/progress/message; the first poll always emits the current state, so late subscribers get it) then one terminal `completed|failed|cancelled` event carrying `result` or `error`. Polls the row every 0.5 s with short-lived sessions (the request session is closed before streaming), `: keepalive` comment every 15 s, closes on terminal state or disconnect. Auth is the normal cookie/Bearer dependency (cookie works with `EventSource`). httpx `ASGITransport` buffers the response, so SSE tests assert on the whole body.
  - Lifespan starts the worker when `RETRIVEX_RUN_WORKER=true` and stops it on shutdown; a job interrupted by shutdown stays `running` until the stale requeue. `retrivex worker [--concurrency N] [--once]` is the standalone worker (`--once` runs queued jobs then exits).
  - No new dependencies.
- Follow-ups for later phases:
  - Routes that start long work should call `queue.enqueue(session, owner_id=..., kind=..., payload=...)` and return 202 `JobAccepted`; handlers go in the owning phase's module, imported at startup so `@register` runs (import it from `main.py`/`cli.py` when added).
  - Handlers must call `ctx.raise_if_cancelled()` between units of work; model-calling routes still need `Depends(limit_model_calls)` and owned resources `owned_or_404`.
  - In compose, run the standalone worker with `RETRIVEX_RUN_WORKER=false` on the API if more than one API process is used.
