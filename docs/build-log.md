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

## P04 — Providers: embeddings and LLM gateway (offline-first) — DONE
- Features: F-EMB-01, F-EMB-02, F-EMB-03, F-EMB-04, F-EMB-06, F-QRY-04, X-OFF-01.
- Acceptance: `uv run pytest tests/unit/test_embeddings.py tests/unit/test_llm.py` pass (64 tests; 1 `local_models` test deselected by design); `make check` pass (92 backend unit tests, 2 frontend). No DB touched, so `make test-int` was not rerun. Tests cover: hash embeddings deterministic, unit-norm and pinned to a golden bucket vector; cos(related) > cos(unrelated) on 3 fixed pairs; respx-mocked OpenAI and Cohere (request shape, 429/503 retry with backoff and `Retry-After`, timeout, no retry on 401, batching of 200 texts, `batch_index` in errors, Cohere `search_document` vs `search_query`); factory errors (unknown, unsupported, missing key, extra not installed); local model loaded once per process; catalogue lists only instantiable models; null/blank LLM reply raises `EmptyReplyError`; `complete_json` retry once then fallback with `source="fallback"`; `get_llm` selection.
- Deviations/decisions:
  - Layout: `providers/errors.py` (typed errors) and `providers/http.py` (shared POST with retry) were added next to the planned files. `ProviderUnavailable` and `ProviderError` subclass `AppError` (code `EXTERNAL_SERVICE_ERROR`, `ProviderUnavailable` is HTTP 503 with `details.reason` in `missing_api_key|not_installed|unsupported|unknown_model|not_configured`; `ProviderError` is 502 with `provider`, `reason`, optional `batch_index`, `upstream_status`). `EmptyReplyError` is a `ProviderError` (`reason="empty_reply"`).
  - `get_embedder(model_id, settings=None)` takes a model id only (catalogue lookup decides the provider). Unsupported spec-catalogue ids (`voyage-3-large`, `bge-m3`, `jina-embeddings-v3`, `nomic-embed-text-v1.5`) give `reason="unsupported"`; alias `embed-v4` -> `embed-v4.0`.
  - Embedder attributes: `model_id, provider, dim, max_tokens, batch_size, price_per_million_tokens` (0.0 for local/offline; the catalogue shows `null` for self-hosted). Batch caps: OpenAI 2048, Cohere 96, hash 512, local 64. Hosted calls: 30 s timeout, 3 retries (backoff 0.5, 1, 2 s; `Retry-After` honoured up to 30 s) on 408/409/425/429/5xx, timeouts and transport errors; the API key and request body never appear in errors.
  - Cohere `embed-v4.0` is requested with `output_dimension=1024` (matches catalogue B.3 and the 1024 HNSW index of D16). Local sentence-transformers vectors are L2-normalised (the old code did not normalise).
  - Hash embedder: tokens `[a-z0-9]+`, suffix strip (`ing|ed|es|s`, stem >= 3 chars), unigrams plus bigrams (bigram weight 0.5), blake2b signed hashing, `1+ln(tf)`, L2. Empty or symbol-only text hashes a fixed sentinel token so every vector is unit-norm. Changing any of this changes stored vectors.
  - Catalogue ids: `retrivex-hash-384/768, text-embedding-3-small/large, embed-english-v3.0, embed-v4.0, all-MiniLM-L6-v2, BAAI/bge-small-en-v1.5`. `list_catalogue(settings)` returns dicts with the F-EMB-06 fields plus `requires_key`, `available`, `unavailable_reason`, `instantiable`, `price_verified=false`, `price_as_of`. Prices are unverified (D11).
  - LLM: `LLM` protocol plus `BaseLLM` template; every implementation gets timing and the central null/blank-reply check from `BaseLLM.complete`. `LLMResult.cost_usd` is `None` for models without a price in `CHAT_PRICES_PER_MILLION` (not guessed). `LLMTask` has `generic` and `answer` only; later phases add members and register fake handlers with `@fake_handler(LLMTask.X)`. A task without a fake handler raises `ProviderError(reason="no_fake_handler")`.
  - Fake `answer` convention: the last user message holds `Context:` and `Question:` sections (`build_answer_prompt` / `parse_answer_prompt` in `providers/llm/fake.py`); the generator phase should build its prompt with that layout so the fake works. Answer = top 2 context sentences by non-stopword overlap, kept in source order.
  - `complete_json(llm, schema, messages, *, fallback, ...)` returns a `JsonCompletion(value, source, error, results)`. Attempt 2 appends a short "reply with only JSON" user message. Provider failures (`ProviderError`, incl. empty reply) count as a failed attempt and end in the fallback with the reason in `error`; `ProviderUnavailable` is re-raised. `error` holds field paths and error types only, never input values.
  - `get_llm`: `auto` = `openai_compat` if `RETRIVEX_LLM_BASE_URL`, `RETRIVEX_LLM_API_KEY` or `OPENAI_API_KEY` is set, else `fake`; `fake` forces fake; `openai_compat` without config raises `ProviderUnavailable`. Default base URL is `https://api.openai.com/v1`; a base URL without key sends no `Authorization` header (Ollama/vLLM). With a schema the request uses `response_format: json_object` plus a system line carrying the schema (technical instruction, not a product prompt).
  - mypy override `ignore_missing_imports` for `sentence_transformers.*` (optional extra). No new dependencies (httpx, numpy, anyio were present).
  - No routes, settings or migrations changed; providers are not wired into `main.py`.
- Follow-ups for later phases:
  - Routes that call models must use `Depends(limit_model_calls)`; long embedding work (P05+) should be a job whose handler calls `await ctx.raise_if_cancelled()` between batches and returns 202 `JobAccepted`; owned resources via `owned_or_404`.
  - The catalogue endpoint/vocabulary should serve `list_catalogue()`; unavailable models must be shown as unavailable, not hidden.
  - Callers must record `provider` from `LLMResult` / `Embedder.provider` on stored outputs so fake and hash results stay labelled.

## P05 — Documents: upload validation, storage, CRUD — DONE
- Features: F-DOC-01, F-DOC-02, F-DOC-03, F-DOC-09, F-DOC-10, F-PRJ-02.
- Acceptance: `make check` pass (128 backend unit tests, 2 frontend); `make test-int` pass (63 integration tests, none skipped; 19 new in `test_documents.py`: fake PDF/ZIP/DOCX/NUL text rejected with 400 and nothing stored, oversize 413 with no leftover file, `.doc` 415 with the exact message, missing filename 400, unknown extension accepted, standalone and project upload, list filter/order/pagination/422 on `per_page=101`, detail without `file_path`, content type `application/pdf` vs `application/octet-stream`, file gone from disk after document delete, after `DELETE /projects/{id}/files/{fid}` and after project delete, project counters follow uploads and deletes, foreign documents and projects are 404, 401 without auth); `alembic upgrade head` / `check` (no drift) / `downgrade 0003` / `upgrade head` pass on a scratch DB; dev DB is at `0004`.
- Deviations/decisions:
  - Size limit is 413 and legacy `.doc` is 415 (plan) instead of the spec's 400. Both use code `BAD_REQUEST` with `details.reason` (`file_too_large`, `legacy_doc`); wrong signature/non-text is 400 `details.reason=invalid_content`. Empty uploads are rejected with 400 `empty_file` (not in the spec).
  - Content checks: PDF `%PDF`; ZIP and DOCX `PK`; text types (txt, md, html, csv, json, xml, yaml, code, config) must be UTF-8 (BOM allowed) with no NUL bytes over the first 64 KiB (an incremental decoder, so a multibyte character split across pieces is fine). Other types (csv/json are text types; `unknown` is not) are unchecked. A cp1252/latin-1 text file is therefore rejected.
  - `documents.file_path` holds a key relative to `RETRIVEX_UPLOAD_DIR` (`<owner>/<project or standalone>/<32 hex><.ext>`), not an absolute path; `storage.resolve` refuses keys that leave the root. Display name is sanitised (basename only, control characters stripped, 255 chars); the stored extension keeps only `[a-z0-9]` (max 16).
  - New document status is `pending` and `is_processed=false` for both upload routes (the spec's conflicting `is_processed: true` for project uploads is dropped). `page_count`, `extracted_text` stay null until P06. Document responses carry `status`, `error`, `sha256`, `page_count`, `metadata` (column `metadata`, ORM `doc_metadata`) and `chunk_count`; `file_path` is never in a schema. Project detail `files` now lists the project's documents newest first (plus `status`).
  - `POST /documents` takes an optional `?project_id=` (spec F-DOC-03). `GET /documents` lists all of the caller's documents (project and standalone). Pagination is the project-wide `{items,total,page,per_page}` (no `pages`).
  - Delete order: the row is deleted and the project recomputed and committed first, then the file is unlinked in a thread. An unlink failure is logged (id/key only) and does not fail the request, so a stuck file could be orphaned; a file already missing counts as deleted. Project delete also removes the per-project directory. Content download of a row whose file is missing is 404 `details.resource=document_file`.
  - Content downloads are served as attachments with `X-Content-Type-Options: nosniff`; only PDFs get a specific content type (spec F-DOC-09).
  - `services/project_stats.recompute` sets `total_files`, `total_chunks` and `dominant_doc_type` (most frequent type, ties alphabetical, null when empty). Documents are not yet processed, so P05 does not enqueue a job or call a model (no `limit_model_calls`, no `ctx.raise_if_cancelled`, no `provider` field here).
  - No new dependencies (python-multipart and anyio were present).
- Follow-ups for later phases:
  - P06: add the `document.process` job and enqueue it from `_store_upload` in `api/documents.py` (documents are left `pending`); set `status`/`is_processed`/`extracted_text`/`page_count`/`error`; call `project_stats.recompute` when counts change; the new upload routes should reuse `UploadValidator`, `storage.store_stream` and `UploadRejected`, and the ZIP/batch routes must use the same per-owner/per-project storage layout.
  - P07: `services/project_stats.chunk_counts` returns 0 for every document until the `chunks` table exists; replace it with a grouped count over `chunks.document_id` (it feeds `chunk_count` and `total_chunks`), and make `chunks.document_id` `ON DELETE CASCADE`.
  - Docs removed through the ORM cascade (user deletion) do not unlink stored files; there is no user-delete route yet.
