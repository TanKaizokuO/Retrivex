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

## P06 — Extraction, ZIP and folder ingestion, background processing — DONE
- Features: F-DOC-04, F-DOC-05, F-DOC-06, F-DOC-07, F-DOC-08, F-ANL-01.
- Acceptance: `uv run pytest tests/unit/test_extract.py tests/unit/test_archive.py` pass; `make check` pass (154 backend unit tests, 2 frontend); `make test-int` pass (82 integration tests, none skipped; 19 new in `test_ingest_jobs.py`: upload enqueues `document.process` and the worker makes a PDF `ready` with newlines, a Markdown table and page/heading metadata; all fixture types extracted; corrupt DOCX, invalid JSON and a PDF without text give `failed` with an error and no retry; missing stored file fails with "The stored file is missing"; reprocess of a failed and of a ready document; ZIP expansion with skipped/failed report, entry limit, over-limit archive rejected with nothing kept, 422 when nothing is ingested, standalone ZIP, foreign project 404; folder batch with one invalid file, 422 and 404 cases). Unit tests cover the 1,200-entry case (1,000 accepted, 200 reported) and the zip bomb (header says 10 bytes, stream holds 5 MB, stops at the budget). No migration in this phase.
- Deviations/decisions:
  - Routes follow the plan, not the spec names: `POST /projects/{id}/documents/zip|batch`, plus standalone `POST /documents/zip|batch` (optional `?project_id=`), `POST /documents/{id}/reprocess` (202 `{job_id}`; 409 while `processing`). ZIP/batch return 201 `{documents, failed, skipped}` where each issue is `{filename, reason, message}` (`reason` is a stable code, e.g. `entry_limit`, `nested_zip`, `macos_metadata`, `hidden_file`, `unsafe_path`, `encrypted`, `corrupt_entry`, `legacy_doc`, `invalid_content`); 422 with the same body in `error.details` when nothing was ingested.
  - Nested ZIP members are skipped and reported (plan), instead of becoming `zip` documents (spec F-DOC-04 test 4). Directory entries are not reported (structure, not content). Entry limit is `RETRIVEX_ZIP_MAX_ENTRIES` (1000, spec said 100 silent) over candidate files after the skip rules; extras are reported `entry_limit`.
  - Size guards: declared sizes are summed first (over `RETRIVEX_ZIP_MAX_TOTAL_MB` rejects the archive), and real uncompressed bytes are counted while streaming (`ByteBudget`/`MemberReader`). Over the limit rejects the whole archive with 413 `zip_too_large`; anything already stored for it is removed. Python's `zipfile` already truncates at the declared size, so the real-count guard is defence in depth (tested directly). A corrupt or encrypted member fails or is skipped on its own. Invalid or unreadable archive is 400 `invalid_zip`; non-`.zip` name is 400 `not_a_zip`.
  - The archive itself is stored through `store_stream` (same validator, size cap and layout) only while it is read, then removed; it is never a document. Members go through `store_document`, the same code path as single uploads (per-member validation, per-file size limit, random names under `<owner>/<project|standalone>/`). Member documents carry `metadata {source_zip, zip_path}`; display name is the member base name.
  - Orchestration lives in `services/ingestion.py` (no FastAPI); `api/documents._store_upload` now delegates to it. Documents and their jobs are created in one transaction (job enqueued with `commit=False`), so a worker never sees a job for an uncommitted document. `JobContext` gained a `settings` field (the handler needs `upload_dir`); handler registration happens by importing `retrivex.ingest.processing` in `main.py` and the CLI worker.
  - Extraction (all synchronous, run via `anyio.to_thread`): PDF keeps `\n` between lines and a blank line between blocks (vertical gap above 0.75 of the line height, tables, headings) and pages; offsets in `metadata.pages/headings/tables`; heading thresholds from F-DOC-06 (1.2x average char size, levels 1/2/3/4 at 2.0/1.6/1.4, lines of 200+ chars are never headings); tables as Markdown pipe tables in reading order with their cell text removed from the line text; PDF info under `metadata.pdf`; counters `page_count`, `extraction_time_ms`, `total_blocks`, `total_tables`. Encrypted PDF (any `/Encrypt`) fails with "encrypted or password-protected"; no text gives "The PDF has no text layer (OCR not supported)". `page_range`/`max_pages` are supported by the function (not exposed on the API). Column detection (spec F-DOC-06) is not implemented: text order is the line order and two-column pages read across the columns; recorded as a limitation. DOCX: heading styles (Title, Heading N) to `#` levels, tables as Markdown, blocks joined by a blank line; heading `start` points at the `#`. Text: UTF-8 with replacement, `code` gets `# File: <name>\n\n`, CSV fields joined by `|` with CSV-style quoting when a field holds `|`, quotes or line breaks, JSON re-serialised (invalid = error with line/column only), HTML visible text one node per line.
  - Processing: `document.process` sets `processing`, then `ready` (`is_processed=true`, `extracted_text`, `page_count`, metadata merged over existing keys) or `failed` with `error` and `is_processed=false`. Deterministic failures complete the job (no retry); an unexpected exception marks the document failed and re-raises so the queue retries (attempt 3 leaves it failed). A document deleted before the job runs completes quietly with `status: missing`. No model is called, so there is no `provider`; the extractor is recorded as `metadata.extractor`. Error text never contains document content. `project_stats.recompute` is called by the upload paths only (counts do not change when processing finishes).
  - `fixtures`: `scripts/make_fixtures.py` (run from `backend/`) writes `backend/tests/fixtures/docs/`; the DOCX bytes are not byte-identical across runs (zip timestamps), the others are. No new dependencies (pdfplumber, python-docx, reportlab were already present).
- Follow-ups for later phases:
  - P07: read `documents.extracted_text` and `metadata.pages/headings/tables` for chunking; only `status = 'ready'` documents have text. Reprocessing a document should invalidate its chunks (the chunk table arrives in P07).
  - Later phases that start a worker for tests must import `retrivex.ingest.processing` (importing `retrivex.main` does it) or pass `handlers={"document.process": process_document}`.
  - F-ANL-01/05: the analysis should treat a `failed` document (no text layer, ZIP) explicitly rather than classifying empty text; `zip` documents are `ready` with empty text.

## P07 — Chunking registry, basic chunkers, invariant suite — DONE
- Features: F-CHK-01, F-CHK-03, F-CHK-04, F-CHK-05, F-CHK-06.
- Acceptance: `uv run pytest tests/unit/chunking -q` (269 passed, 0.7 s); `make check` pass; `make test-int` pass (82; the DB was not touched). Explicit tests: `overlap >= chunk_size` raises a pydantic `ValidationError`; `overlap = chunk_size - 1` terminates for fixed, sentence, paragraph and recursive. The invariant suite (hypothesis plus 9 fixture texts x 6 size/overlap pairs, plus a 200 KB timing check, about 0.1 s each) runs over `implemented_methods()`, so later strategies join once they are registered.
- Deviations/decisions:
  - Package `retrivex.chunking` (`base`, `registry`, `text_utils`, `fixed`, `sentence`, `paragraph`, `recursive`). Pure logic: no FastAPI or DB imports. Uniform signature `fn(text, config, context: ChunkingContext | None)`; `ChunkingContext` is a placeholder (embedder, llm, title, metadata) that P08 may extend.
  - The registry lists all 9 names with metadata (`size_controlled`, `needs_embedder`, `needs_llm`, `params`). The 5 strategies of P08 have `fn=None`; `chunk_text` raises `ChunkingMethodUnavailable` (400) for them, and P08 attaches implementations with `register_chunker(name, fn)`. Unknown names raise `UnknownChunkingMethod` ("Unknown chunking method: x"). `errors.py` maps `ChunkingError` to 400 `BAD_REQUEST`. The method name is deliberately not validated inside `ChunkConfig` (a pydantic validator would turn it into a 422).
  - `ChunkConfig` also carries `min_chunk_size`, `threshold`, `threshold_percentile`, `window_size` (spec F-CHK-01 ranges); `extra="forbid"`; chunk_size 32-8192 (plan), default method `recursive`.
  - Overlap design (all of fixed excepted): base spans are packed to `chunk_size - overlap`, then each base after the first is extended backwards by up to `overlap` characters, snapped forward to a word start, with starts forced strictly increasing. So chunks stay <= `chunk_size` and overlap applies at every join. `fixed` is plain windows with step `chunk_size - overlap`.
  - Sentence and paragraph chunks are exact source slices (original newlines are kept), not the spec's "joined by one space"; this is required by the slice invariant. Bases are trimmed of edge whitespace. Chunk metadata: sentence `{sentences}`, paragraph `{paragraphs, split?}`.
  - Paragraph chunking: no overlap between packed paragraphs; an oversized paragraph is split with the recursive chunker (configured overlap applies inside it only).
  - Sentence splitter: regex on `.!?` plus closers followed by whitespace; no split after known abbreviations, single capital initials, a following lowercase letter, or digit-digit; a period not followed by whitespace never splits (decimals, URLs); blank lines are hard boundaries.
  - No new dependencies (hypothesis was already a dev dependency).
- Follow-ups for later phases:
  - P09 (not P07: no `chunks` table exists before migration 0005): replace `services/project_stats.chunk_counts` (zero stub from P05) with a grouped count over `chunks.document_id`, make `chunks.document_id` `ON DELETE CASCADE`, and invalidate a document's chunks when it is reprocessed (P06). Chunk only `status = 'ready'` documents, from `extracted_text`; `metadata.pages/headings/tables` offsets are for heading_based (P08) and page mapping.
  - P08: register `heading_based, code_aware, sentence_window, semantic, contextual` via `register_chunker`; the invariant suite picks them up (set `size_controlled` accordingly). Handlers that run chunking in jobs call `ctx.raise_if_cancelled()`; model-calling routes (contextual with LLM, semantic) use `Depends(limit_model_calls)`; stored outputs record `provider`.

## P08 — Structural, semantic and contextual chunkers; preview endpoint — DONE
- Features: F-CHK-07, F-CHK-08, F-CHK-09, F-CHK-10, F-CHK-11, F-CHK-12.
- Acceptance: `uv run pytest tests/unit/chunking -q` (602 passed; the invariant suite, hypothesis properties, the 9 fixture texts x 6 size/overlap pairs and the 200 KB timing check now run over all 9 strategies); `make check` pass; `make test-int` pass (92 passed, including 10 in `tests/integration/test_preview.py`).
- Deviations/decisions:
  - New modules in `retrivex.chunking`: `headings.py` (ATX + setext headings, fenced-block finder, section spans; headings inside fences are not headings), `heading_based.py`, `code_aware.py`, `sentence_window.py`, `semantic.py`, `contextual.py`, `context_text.py` (deterministic context, a leaf module), `bridges.py` (async provider to sync callable adapters). All 9 names are implemented; the registry flags: heading_based, code_aware, semantic and contextual are `size_controlled` (heading sections and code blocks are sub-split to `chunk_size`, which is stricter than the spec's "unbounded"); sentence_window is not (it counts sentences).
  - `ChunkConfig` gained `window_overlap` (sentences, validated `< window` inside the chunker, 400) and `base_method` (contextual, default `recursive`); `window_size` now defaults to 0 = method default (sentence_window 3, semantic 1) instead of 1. For sentence_window the character `overlap` is ignored: the spec's sentence overlap (default 50 making the stride 1) is replaced by an explicit `window_overlap` (default 0, stride = window - overlap).
  - `ChunkingContext` gained typed collaborators: `embedder` (sync `EmbedFn`), `embedder_name`, `llm` (sync `ContextFn`), `llm_model`, `max_doc_chars`, `doc_sha`, `cache`, `stats`, `check_cancel`. Chunking is sync pure logic run in a worker thread; `chunking.bridges.build_context(embedder=, llm=, ...)` adapts the async providers with `anyio.from_thread.run`, so callers do `await anyio.to_thread.run_sync(chunk_text, text, config, ctx)`. `check_cancel` is called per embedding batch and per contextual chunk: job handlers pass `ctx.raise_if_cancelled`.
  - heading_based: heading metadata `heading`, `level` (0 before the first heading), `heading_path` (list); sub-split sections add `section_part/section_parts`. PDF/DOCX `metadata.headings=[{text,level,start}]` replace the Markdown scan when passed in `ChunkingContext.metadata["headings"]`.
  - code_aware: fenced blocks (backtick and tilde) are `type: "code"` with `language`; prose between them is one `type: "prose"` chunk per blank-line paragraph. A block over `chunk_size` is split at top-level Python/JS `def`/`class`/`function`/arrow boundaries (decorators attach to their definition), packed up to the size, then by lines (the plan overrides the spec's "regardless of size"). An unclosed fence runs to the end and counts as code (the spec treated it as prose). Text without fences but with top-level definitions is treated as one code region.
  - semantic: sentences (units over `chunk_size` are word-split), embeddings in batches of 64, breakpoints where `1 - cosine` of the mean left/right windows is strictly above the `threshold_percentile` (default 90) of all gap distances, honouring `min_chunk_size`; `chunk_size` is a hard maximum that wins over the minimum. `threshold` (similarity) is unused here. With no embedder injected it uses `retrivex-hash-384` and says so in `metadata.embedding_model`; `split_distance` records the gap that opened the chunk. The hash embedder is lexical, so on tiny inputs several gaps can tie; strict `>` then yields no split rather than guessing.
  - contextual: `text` stays the exact source slice; `metadata.context` (<= 400 chars, about 100 tokens), `metadata.embed_text = context + "\n\n" + text`, `context_source` (`deterministic` | `llm`), `context_provider`, `base_method`, `context_error` on a per-chunk failure (that chunk falls back to the deterministic context and the failure is counted, never hidden). Real LLM: task `contextualize_chunk` (new `LLMTask`), document excerpt of `max_doc_chars` (default `RETRIVEX_CONTEXTUAL_MAX_DOC_CHARS`) centred on the chunk, cache keyed (doc sha, start, end, model) in `ChunkingContext.cache`, cost/tokens/calls/failures/cache hits in `ctx.stats["contextual"]` (`cost_usd` is None if any call used an unpriced model). `ProviderUnavailable` is not swallowed. The prompt lives in `providers/llm/prompts.py` (hint block Title/Section/Lead first so the fake model reads it without parsing the document). The FakeLLM handler returns the deterministic context, and a result whose provider is `fake` is labelled `deterministic`.
  - Preview: `POST /api/v1/preview/chunking` (auth required) body `{text <= 200000 chars, config: ChunkConfig, title?}` returns `{chunks:[{id:"preview_i", text, start, end, metadata}], metrics:{count, avg_size, min, max, coverage}, method, embedding_model, context}`. Same code path as a project run. `overlap >= chunk_size` and out-of-range numbers are 422; unknown or unavailable method and bad `window_overlap` are 400; over-long text is 422. Semantic and contextual (and contextual over a semantic base) count against `limit_model_calls` via the new `ratelimit.check_model_call_limit` (the dependency now delegates to it); the other methods are not limited. Embedder is `RETRIVEX_DEFAULT_EMBEDDING_MODEL`, LLM is `get_llm(settings)` (fake offline).
  - Existing test changed: `test_known_but_unimplemented_method_is_explicit` no longer skips; it blanks the semantic registry entry with `monkeypatch` and asserts `ChunkingMethodUnavailable`.
  - No new dependencies.
- Follow-ups for later phases:
  - P09: when chunking documents, build the context with `chunking.bridges.build_context` and run `chunk_text` in `anyio.to_thread`; pass `ChunkingContext.metadata["headings"]` (and `title`) from the document; persist `metadata.embed_text` and use it for embedding and keyword indexing for `contextual`; persist `ctx.stats["contextual"]` and record `provider`/`context_source` with the stored chunks; share `ChunkingContext.cache` across a run (it is in-memory only); call `ctx.raise_if_cancelled()` through `check_cancel`. `services/project_stats.chunk_counts` is still the zero stub (P09 chunks table).
  - The contextual prompt must be copied verbatim into `docs/prompts.md` (D14) when that file is created, with a sync test against `providers/llm/prompts.py`.
  - Contextual LLM calls are sequential per chunk (no concurrency); fine for the offline default, may need a bounded gather for large real-provider runs.

## P09 — Chunk persistence, embedding job, per-dimension vector storage, chunk browsing — DONE
- Features: F-CHK-02, F-CHK-14, F-CHK-15, F-EMB-05, F-EMB-07, F-EMB-08.
- Acceptance: `make check` pass (762 backend unit tests, 2 frontend); `make test-int` pass (112; 20 new in `tests/integration/{test_chunk_run,test_embeddings_api}.py`). Covered: a 3-document project chunked and embedded with the hash embedder (`is_complete` true, project `total_chunks` and document `chunk_count` real); re-run without `force` skips all files, a changed config re-chunks, `force` re-chunks; `retrivex-hash-768` stored next to 384 (`vector_dims` 384 and 768 rows, EXPLAIN uses `ix_chunk_embeddings_hnsw_384` / `_768`); similarity returns the on-topic document first, wrong length / NaN / both-or-neither of text and vector are 422; 250 chunks embed as batches 100/100/50; a failing batch is retried once, reported with its chunk ids, the others succeed and `is_complete` stays false until a later run embeds the rest; wrong-size vectors are rejected before any write; reprocess removes chunks and recomputes the project; deleting a document cascades chunks and embeddings; contextual chunks persist `embed_text` and stats and are keyword-searchable through the generated `tsv`; foreign projects/documents/chunks are 404.
- Deviations/decisions:
  - Migration 0005: `chunks` (spec fields minus `embedding` and `pipeline_version_id`, which has no table until the pipeline phases and is written by nothing; plus `project_id` (cascade), `config_hash`, `start_char`, `end_char`, `embed_text`; `parent_chunk_id` SET NULL; `document_id` CASCADE; `tsv` GENERATED ALWAYS from `coalesce(embed_text, text)` with a GIN index), `chunk_embeddings(chunk_id cascade, model_id, dim, provider, embedding vector, created_at)` PK `(chunk_id, model_id)` (a `provider` column was added so each stored vector says who made it), partial HNSW indexes `(embedding::vector(N)) vector_cosine_ops WHERE dim = N` (m 16, ef_construction 64) for 384, 768, 1024, 1536. Dimensions above 2000 (3072) have no ANN index: searches cast to `vector(N)` and scan exactly; `similar` reports `index: "hnsw" | "exact"`. Ownership of chunks is checked through `chunks.project_id -> projects.owner_id` (no `owner_id` column).
  - `POST /projects/{id}/chunk` body `{config?: ChunkConfig, embedding_model?, force}` (not the legacy flat `method/chunk_size/overlap`); omitted fields fall back to `projects.corpus_config.chunking` / `.embedding_model`, then to the defaults, and the resolved values are written back to `corpus_config`. 400 for no documents, unknown method or unknown embedding model; typed 503 for a model that needs a missing key or extra; 409 while a `project.chunk` job for the project is queued or running; counts against `limit_model_calls`. 422 for `overlap >= chunk_size`.
  - Skip rule: a document is skipped when all its stored chunks carry the same `config_hash`; the hash covers the ChunkConfig, the extracted text and, for semantic/contextual, the embedder / LLM identity. Documents that are not `ready` (or have no text) report `extraction_failed`; a `ChunkingError` on one document reports `chunking_failed` for that file and the run continues. `status` of a file is `done | skipped | extraction_failed | chunking_failed`.
  - Embedding: batch size is `min(embedder.batch_size, 100)`, keyset-paged by chunk id so a failed batch is never re-selected inside one run; each batch gets 2 attempts (on top of the providers' own HTTP retry); failures are recorded in the job result (`embedding.failures` with batch index, error and up to 20 chunk ids; `failed` is exact) and the job result `status` is `partial` instead of `completed`. `ProviderUnavailable` is not a batch failure and fails the job. The text embedded is `coalesce(embed_text, text)`.
  - `GET /projects/{id}/chunk-status` adds `embedding_model` (query `embedding_model`, default the project's); `is_complete` is true only when all chunks have a vector for that model (the spec's "any embedded" was a listed gap).
  - Similarity is `POST /projects/{id}/chunks/similar {text | vector, limit<=100, embedding_model?, document_id?}`; all vector SQL is parameterised (vector passed as text, dimension cast from the catalogue int). A text query counts against the model-call limit; a vector query does not. Results carry `provider` (the embedder's, null for raw vectors).
  - `GET /embeddings/models/{id}` accepts ids with a slash (`BAAI/bge-small-en-v1.5`). `POST /embeddings/recommend` ranks by matching `best_for` tags then quality tier (premium 3, standard 2, baseline 1), then availability, then id; a doc type with no mapping is used verbatim as a tag; every model is listed with `available`, and `best_available` names the top one that can run now. The doc-type to tag table lives in `providers/embeddings/recommend.py`. `POST /embeddings/compare` follows the plan: any unknown id is a 404 that lists all unknown ids.
  - Follow-ups addressed: `chunk_counts` is a real grouped count; chunks are deleted when a document is reprocessed (endpoint and handler) with project counters recomputed; contextual/semantic chunking uses `chunking.bridges.build_context`, `check_cancel` via `ctx.raise_if_cancelled`, a cache shared across the run, the document's headings and title; the aggregate contextual stats and `context_provider` are in the job result; chunk metadata keeps `context_source` / `context_provider`.
  - `docs/prompts.md` does not exist yet (D14 creates it in a later phase), so the contextual prompt was not copied; the follow-up stands.
  - No new dependencies (`pgvector` was already declared).
- Follow-ups for later phases:
  - Retrieval phases: query `chunk_embeddings` with `WHERE e.model_id = :m AND e.dim = N` and `e.embedding::vector(N)` so the partial HNSW index is used; keyword search uses `chunks.tsv`.
  - The prompts phase must create `docs/prompts.md` with the `contextualize_chunk` prompt verbatim (`providers/llm/prompts.py`) and a sync test.
  - `corpus_config` now holds `chunking` and `embedding_model`; the project PATCH endpoint does not yet expose them (the chunk run writes them).
  - Contextual LLM calls are still sequential per chunk.

## P10 — Retrieval core over a shared SearchBackend (Postgres and in-memory) — DONE
- Features: F-RET-01, F-RET-02, F-RET-03, F-RET-04, F-RET-05, F-RET-09, F-RET-17.
- Acceptance: `make check` pass (797 backend unit tests, 35 of them new in `tests/unit/test_retrieval_memory.py`); `make test-int` pass (127 total, 15 new in `tests/integration/test_retrieval_pg.py`). Both files run the same 12 contract cases from `tests/retrieval_contract.py` (on a deterministic hash-384 corpus of three project-A documents, one never-embedded chunk and a project B that repeats the cooking text): every available strategy returns non-empty ranked results, semantic equals brute-force cosine, a wrong vector length is rejected, punctuation and quotes do not error, project B never leaks into A, filters are applied before ranking and still return top_k, hybrid is the weighted sum of min-max legs, MMR selection, parent-document merging, unembedded chunks are excluded from vector legs, a missing embedding is reported as `degraded`. The Postgres file also checks via `EXPLAIN` that the vector query hits the partial HNSW index.
- Deviations/decisions:
  - `retrieval/base.py`: `RetrievedChunk`, `RetrievalRequest`, `RetrievalFilters` (document_ids, file_type, metadata JSONB containment, date_after/date_before, min_chunk_size), `RetrievalResult(chunks, strategy, status ok|degraded, notes, legs)`, `RetrievalError(reason, ...)` and the `SearchBackend` protocol (`vector_search(..., with_vectors)`, `keyword_search`, `get_chunks`, `neighbors`). `RetrievalError` is mapped to a 400 envelope with `details.reason` (`strategy_unavailable`, `strategy_unknown`, `invalid_top_k`, `vector_dimension_mismatch`, ...) in `errors.py`; the wrong-length vector case is reported by the query endpoint phase as 422.
  - Postgres backend is always scoped by `chunks.project_id` plus `model_id` and `dim`; the vector query uses `e.embedding::vector(N)` and `e.dim = N` so the partial HNSW index is used (dims above 2000 are an exact scan). With pgvector >= 0.8 it sets `hnsw.iterative_scan = strict_order` so filters do not starve results. Keyword uses `websearch_to_tsquery('english', :q)` and `ts_rank_cd` on the generated `chunks.tsv` (contextual chunks are indexed with their context). Filters are WHERE conditions (before ranking). All values are bound parameters.
  - Memory backend: numpy cosine plus own BM25 (k1 1.2, b 0.75; lowercase alphanumeric tokens, stop words and light suffix stripping). Documented difference (D18): Postgres keyword is AND over terms, BM25 is any-term; the backends agree on relevance, not absolute keyword scores.
  - Strategies: `semantic`, `keyword` and `hybrid` return min-max normalised scores (all-equal legs normalise to 1; raw and normalised legs kept in `scores`); `mmr` is zero-norm safe, over `fetch_k`, and keeps the raw query cosine as `score`; `parent_document` is small-to-big (D19): top hits are expanded with neighbours of the same document up to `parent_size` (2000 chars), the overlap prefix is trimmed using char offsets, overlapping parents are merged into the higher-scored one with `child_chunk_ids`; `metadata_filter` is hybrid with a 3x pool and filters. No query embedding gives an empty `degraded` result with a note, never an error.
  - Registry has 19 entries (18 in the guide per D9, plus `semantic` with `in_guide:false`; `vector` is an alias): 6 `available` (semantic, keyword, hybrid, mmr, parent_document, metadata_filter), 5 `planned` for P11 (`hyde`, `multi_query`, `query_expansion`, `sentence_window`, `ensemble`) and the 8 L1 strategies `deferred`; requesting a non-available one raises `strategy_unavailable` (400).
  - `pyproject.toml`: pytest `pythonpath` now includes `tests` so the shared `retrieval_contract` module imports from both unit and integration tests. No new dependencies; no migration.
  - Not done here by design: no HTTP route exposes retrieval yet (query endpoints are P11); `docs/prompts.md` still does not exist (the prompts phase creates it, with the `contextualize_chunk` prompt verbatim); migration 0005 still omits `pipeline_version_id` (pipeline phases).
- Follow-ups for later phases:
  - P11: build `PgSearchBackend(session, project_id, model_id, dim)` per request after `owned_or_404`, embed the query via the project's embedding model (`limit_model_calls`), call `registry.get_strategy(name)`, map `RetrievalResult.status/notes` into the response and add `provider`; implement the five `planned` strategies in `registry._IMPLEMENTATIONS` and flip their status.
  - The benchmark harness and exported app use `MemorySearchBackend(chunks, project_id)` with `MemoryChunk` rows.

## P11 — Sentence-window and ensemble retrievers, query augmentation, query endpoints, tracing — DONE
- Features: F-RET-06, F-RET-11, F-QRY-01, F-QRY-02, F-QRY-05, F-QRY-06, F-QRY-07, X-TRC-01.
- Acceptance: `make check` pass (818 backend unit tests; 21 new in `tests/unit/test_augment.py` plus 4 new shared contract cases that run on the memory backend); `make test-int` pass (145 integration tests; 14 new in `tests/integration/test_query_api.py`; the 16 shared contract cases now also run on Postgres). The API tests cover: every available method (and the `vector` alias) returns results with embed/augment/retrieve stages in the trace; an LLM 500 (respx) gives `augmentation.status=="failed"`, `queries==[original]`, and results identical to the plain query; 422 on `top_k` 0/101; 400 `details.reason` for `strategy_unknown`, `strategy_unavailable`, `conflicting_augmentation`, `invalid_ensemble_child`; 404 for another user's project; 401; 429; filters; enriched metrics and coverage = embedded / total.
- Deviations/decisions:
  - Registry: the 5 `planned` strategies are now `available` (11 available, 8 deferred, none planned): `hyde`, `multi_query`, `query_expansion`, `sentence_window`, `ensemble`. The three LLM ones are strategies that wrap `request.base_method` (default `hybrid`); `augmentation` on the endpoint can also wrap any other method (`method=mmr, augmentation=multi_query`). `method=hyde` plus a different `augmentation` is 400 `conflicting_augmentation`. Nothing falls back silently: unknown or unavailable methods are 400 with `details.reason`.
  - `RetrievalRequest` gained optional fields `window`, `variants`, `children`, `rrf_k`, `base_method`, `embed` (async texts to vectors) and `augmenter`. A strategy that needs a service it was not given degrades with a note (`sentence_window` without `embed`) or is refused (`llm_required`, 400). `SearchBackend` gained `document_texts(ids)` (Postgres reads `documents.extracted_text`; `MemorySearchBackend(..., documents=...)` takes a mapping). Additive, both backends and the contract updated.
  - `sentence_window` (retriever, distinct from the chunker): vector hits (2 x top_k), all sentences of all hits embedded in one request, best sentence by cosine, window of `window` (default 3) sentences each side cut from the DOCUMENT text (exact source slice, so it can reach past the chunk), else from the chunk (`metadata.window_source`). `score` is the sentence similarity (the chunk's score stays in `scores.chunk`). Embedding failure or no embedder: hits keep their own text/score, `status=degraded` plus a note (spec bug fix). Overlapping windows of one document merge into the better one. Uses the shared splitter, so abbreviations do not split.
  - `ensemble`: RRF (k from `rrf_k`, default 60) over children (default `semantic`, `keyword`) run one after the other on the one session, each asked for `max(top_k, fetch_k)`; keyed by chunk id. Children cannot be `ensemble`, LLM strategies or unavailable ones.
  - Augmentation (`retrieval/augment.py`): `AugmentationResult(status ok|failed, queries, error, source llm|fake, provider, model, tokens, cost, cached, calls, metadata)`. Failure (ProviderError after the provider's retries, an empty reply, or no usable variants) means the original query is retrieved and the failure is reported (also `status=degraded` plus a note on the retrieval); prompt text is never used. `ProviderUnavailable` (LLM not configured) is not swallowed: 503. Multi-query: original + up to `variants - 1` rewrites, rewrites of 3 chars or fewer dropped, fenced JSON or line-by-line parse, variants embedded in one batch, retrieved sequentially, fused with RRF. HyDE: the hypothetical answer is embedded and drives the vector leg; **the keyword leg keeps the original query** because Postgres keyword search ANDs every term of a long passage (deviation from the spec text, which uses the passage for both). Expansion: expanded text (original kept in front) used for both legs. An embedding failure is retried once, then reported (HyDE/expansion use the original query, multi-query variants reuse the original vector).
  - Cache: `TTLCache` (1000 entries, LRU, 1 h TTL, injectable clock) keyed by (task, provider, model, params, query); a hit reports `cached: true`, `calls: 0`, cost 0; failures are not cached. The default cache is process-wide.
  - Fake LLM tasks `multi_query`, `hyde`, `query_expansion` are rule-based (keyword variants; keyword passage; small synonym table). Prompts for them live in `providers/llm/prompts.py`; `docs/prompts.md` still does not exist (the prompts phase must add them with the contextual prompt).
  - Trace (`retrieval/trace.py`): `Trace` context manager and `Trace.stage(name)`; stages `{name, started (UTC ISO), ms, provider, model, tokens, cost_usd, status ok|failed|degraded|skipped, detail}`. The query trace always has `embed`, `augment` (`skipped` when none requested) and `retrieve`. Embedding tokens are estimated (chars / 4) and flagged `tokens_estimated`; LLM tokens come from usage; an unknown price is `null`, never guessed. Details hold ids, counts and notes, never text.
  - Endpoints: `POST /projects/{id}/query` and `POST /projects/{id}/query/enriched` (same body and selection logic; `limit_model_calls`; `owned_or_404`). Body fields: `query`, `method`, `top_k` 1-100, `alpha`, `mmr_lambda`, `fetch_k` 1-200, `augmentation` (`multi_query|hyde|expansion`), `variants` 1-5, `filters`, plus `embedding_model`, `children`, `window`, `parent_size`, `rrf_k`. Response: `results` (with filename, scores, rank, stage), `status`, `notes`, `legs`, `embedding {model, provider, dim}`, `augmentation`, `trace`. Enriched adds `metrics` (embedding/augmentation/retrieval/total ms, score count/max/min/mean/spread/top_gap, index total/embedded/coverage_pct/avg_chunk_chars, a plain-text hint). The query is embedded with the project's stored embedding model (or the body's); a chunk set not embedded for that model returns no vector hits. A test or deployment can inject an LLM with `app.state.llm`; otherwise `get_llm(settings)`.
  - `embed` for augmented queries and sentences uses `embed_documents` (batching); for Cohere variants this uses the document input type, which is a small quality loss.
  - Changed an earlier phase test: `test_vector_search_uses_the_partial_hnsw_index` (P10) also turns off `enable_bitmapscan` and `enable_sort`; once the test table had statistics the planner picked a btree scan plus sort on 50 rows. The assertion is unchanged (HNSW is in the plan). `test_retrieval_memory` now expects 11 available strategies.
  - No new dependencies and no migration.
- Follow-ups for later phases:
  - `docs/prompts.md` (D14) must include the multi-query, HyDE and expansion prompts from `providers/llm/prompts.py` with the sync test.
  - Migration 0005 still lacks `pipeline_version_id` (pipeline phases). The benchmark and exported app should build `RetrievalRequest(embed=..., augmenter=Augmenter(llm))` and `MemorySearchBackend(chunks, project_id, documents=...)`.
  - Rerankers (next retrieval phase) can add a `rerank` stage to `Trace` after `retrieve`; the response's `trace.stages` is open-ended.

## P12 — Rerankers — DONE
- Features: F-RRK-01, F-RRK-02, F-RRK-03, F-RRK-05, F-RRK-06, F-RRK-07, F-RRK-08, F-RRK-10, F-RRK-11, F-RRK-12, F-RRK-13 (F-RRK-04 Cohere and F-RRK-09 pairwise are not in this phase: listed as `deferred`).
- Acceptance: `make check` pass (873 backend unit tests: 51 new in `tests/unit/test_rerankers.py`, 4 in `tests/unit/test_prompts_doc.py`; ruff, mypy and the frontend checks clean); `make test-int` pass (170 integration tests, 25 of them new in `tests/integration/test_rerank_api.py`). Covered: every available method puts the relevant document first on a fixed case (unit and API); `cross_encoder` / `cross-encoder` / `bge` without the extra give 400 `reranker_unavailable` (a stubbed-model unit test covers the path with the extra, a `local_models` test covers the real model); pointwise with a failing LLM gives `status partial` with the failed document unscored, and every call failing gives 502 `reranker_failed`; unknown method, `provider` / `model` parameter keys, documents without text and lambda outside 0-1 are 400; the rerank route is rate limited (429).
- Deviations/decisions:
  - New package `retrivex/rerank/` (pure logic): `base` (`Reranker`, `RerankResult(items, status ok|partial, implementation, score_kind, error, provider, model, notes, unscored_ids, stages, usage)`, typed `RerankerInvalid` 400, `RerankerUnavailable` 400 `details.reason=reranker_unavailable` plus `cause`, `RerankerFailed` 502 `reranker_failed`), `simple` (rrf, lost_in_middle, diversity, contextual), `bm25` (also the `flashrank` name, which reports `implementation:"bm25"` and a note), `cross_encoder` (also `bge`), `llm` (pointwise, listwise), `cascade`, `registry`. Scores go to `scores["rerank"]` and `score`; the previous score is kept as `scores["input"]`; `rank` is rewritten (1-based), `stage="rerank"`. `score_kind` says what the score is (`lexical`, `model`, `llm_grade`, `rank_fusion`, `relevance`, `positional`, `none`).
  - Never invented scores. Pointwise: a document the model cannot grade (provider error, unparseable reply, a range like "0-10") is in `unscored_ids`, has no `scores["rerank"]`, goes after the scored ones and the result is `partial`; all documents failing is `RerankerFailed` (502). Listwise: scores are `1/(final position)` and labelled `positional` (spec); documents in no successful window are unscored and the result is `partial`; no window succeeding is `RerankerFailed`. Cross-encoder load or predict failure and a diversity embedding failure are `RerankerFailed` (spec said "unscored"; a typed failure is what the plan asks). A missing LLM configuration (`ProviderUnavailable`, 503) is never swallowed. Pointwise runs with bounded concurrency 5 (`asyncio.Semaphore`); cross-encoder scoring runs in `anyio.to_thread` and models are cached per process.
  - Cascade default is `bm25` keep 20 then `llm_pointwise` keep 5 (plan, offline-first; the spec's FlashRank + cross-encoder needs the extra). A stage that cannot be built or run is recorded as `skipped` (with its error) in `stages`, its input is only truncated to `keep`, the result is `partial`; all stages skipped is `RerankerFailed`. Cascades cannot nest. `contextual` defaults to the `bm25` base (spec: cross-encoder) for the same reason. The prefix reads chunk metadata (`source` falls back to `filename`, `section` to `heading_path`); null metadata is fine.
  - Method names are registry keys with aliases (`cross-encoder`, `llm`, `listwise-llm`, `lost-in-middle`, ...). The request default `method` is `bm25` (spec: cohere, which is not built). Unknown names are 400 `unknown_method`; `parameters` are validated per method with `extra="forbid"`, so `provider` / `model` keys and unknown keys are 400 `invalid_parameters` (the F-RRK-01 collision fix). A document without a non-blank `text` is 400 `document_text_missing` (a 400 rather than a 422, per spec), with the indexes. `model` is accepted only by cross_encoder, bge and the LLM methods. `top_k` 1-100 and at most 500 documents are schema (422) limits.
  - `diversity` embeds with `settings.default_embedding_model` (or `parameters.embedding_model`), `embed_query` for the query and `embed_documents` for the texts (two calls, not the spec's one, so Cohere input types stay right); `scores["rerank"]` is the raw cosine relevance and `scores["mmr_rank"]` the selection position. `rrf` ignores input scores (1/(k+position)); `fuse` reuses `retrieval.ensemble.rrf_fuse`.
  - API: `POST /api/v1/rerank` (auth, `limit_model_calls`, `extra="forbid"`) and `GET /api/v1/rerank/methods` (status `available|unavailable|deferred`, defaults, parameters, known cross-encoder models). The response records `provider`, `model`, `implementation`, `score_kind`, `usage` (calls, tokens, cost; `null` when unpriced), per-document `index`, `score`, `scored`, and the cascade `stages`. The request's documents are stateless: there is no owned resource, so `owned_or_404` does not apply; there is no job, so no `ctx.raise_if_cancelled()`. No migration, no new dependency (numpy and sentence-transformers' optional extra were already there).
  - Fake LLM: new tasks `rerank_pointwise` (0-10 from the share of query words in the document) and `rerank_listwise` (passages sorted by token overlap, ties in prompt order).
  - `docs/prompts.md` now exists (D14): the multi-query, HyDE and expansion prompts (system and lead), the contextual-chunking system, instruction and user template, the shared query user template and the two rerank prompts, verbatim. `providers/llm/prompts.py` now keeps every text in `PROMPTS` (the builders use the same constants; output is unchanged) and `tests/unit/test_prompts_doc.py` fails when the file and the code differ.
  - Local-model tests: the cross-encoder paths are unit-tested with a stubbed `CrossEncoder` (load once, off the event loop, failure typing, the `bge` default); one `local_models` test with the real model is deselected by default like the embedding one. Without the extra, `cross_encoder` / `bge` give 400 `reranker_unavailable` (integration test, skipped only when the extra is installed).
  - Not wired into `/query`: no `rerank` trace stage yet.
- Follow-ups for later phases:
  - A pipeline reranker node (F-PIP-07) should call `rerank.registry.build(method, model, parameters, BuildContext(settings, llm))` and `Reranker.rerank`; the query path can add a `rerank` stage to `Trace` after `retrieve`. F-RRK-04 (Cohere) and F-RRK-09 (pairwise) remain `deferred` in the registry.
  - Migration 0005 still lacks `pipeline_version_id` (pipeline phases). Handlers of later job kinds must call `ctx.raise_if_cancelled()`; model-calling routes `Depends(limit_model_calls)`; owned resources `owned_or_404`; stored outputs record `provider`.

## P13 — Answer generation, pipeline-test endpoint, LLM judges — DONE
- Features: F-QRY-03, F-EVL-11, F-PRJ-05 (plus the P12 follow-up: `rerank` stage on `/query`).
- Acceptance: `make check` pass (896 backend unit tests, 23 new in `tests/unit/test_generation.py`; ruff, mypy and the frontend checks clean); `make test-int` pass (190 integration tests, 20 new in `tests/integration/test_pipeline_test_api.py`). Covered: the answer has at least one valid `[n]` citation that maps to the right chunk and filename; a failing generation gives `answer.status=failed` with the reason and the judge is skipped (no judge call made); a judge that stays invalid after one retry gives `judge_failed` with no scores or verdict; empty, blank and unknown-key inputs are 422; `test_prompts_doc_in_sync` passes; camelCase and snake_case configs give the same run; the configured reranker runs and traces; both new routes are 404 for another user, 401 anonymous and rate limited (429).
- Deviations/decisions:
  - New package `retrivex/generation/`: `prompts.py` (every prompt text a constant, builders, and the parsers the fake model uses; `GENERATION_PROMPTS` is merged into `providers.llm.prompts.PROMPTS` so there is still one registry and one sync test), `answer.py` (`generate_answer`, `resolve_citations`), `judge.py` (`judge_answer`, `judge_chunks`). Prompts are in `docs/prompts.md` verbatim: `answer.*`, `judge_answer.*`, `judge_chunks.*`.
  - Retrieved text is delimited data: the context is `[n] text` lines (one line per chunk, cut to `context_chars`, default 600) inside `<context>`; the question, answer, query and each chunk sit inside tags, and a delimiter tag inside the data is neutralised (`</context>` becomes `<\/context>`), so a chunk cannot close its block or add a chunk. The system prompts say the data is not instructions.
  - Answer: defaults are the spec's (temperature 0.7, 512 output tokens, top 5 chunks, 600 chars each) and are now configurable under `config.generation`. Citations `[n]` / `[n, m]` are resolved to chunk and document ids; a number outside 1..n goes to `invalid_citations` and is never mapped; a note says when nothing is cited. No chunks gives `status=skipped` without a model call; a provider error gives `failed` with `reason: message` and empty `text` (the error is never presented as an answer). `ProviderUnavailable` (no model configured) is still 503.
  - Answer judge: `JudgeScores{relevance, faithfulness, completeness: 1-5, verdict: good|acceptable|poor, reasoning}` through `complete_json` (temperature 0.1, one retry). `judge_failed` carries the error and no scores (the internal fallback object is never returned). The spec's `overall_grade` is not returned (the plan lists five fields); a judge is skipped (`status=skipped`, reason in `error`) on generation failure or `config.judge=false`.
  - Chunk judge: `POST /projects/{id}/chunk-judge {query, chunk_ids | chunks, model?}`. The model's JSON object is returned as `evaluation` untouched; a reply that is not a JSON object gives `status=unparsed` and `{feedback: <raw reply>, overall_grade: "?"}` (spec F-PRJ-05). No chunks, both inputs, a malformed entry (no text/content, non-numeric or boolean score, not an object) and more than 20 chunks are 400 with `details.reason`; a model failure is 400 "LLM evaluation failed"; a chunk id outside the project is 404. Scores are shown to three decimals in the prompt. The spec path `llm-judge` is `chunk-judge` here (plan).
  - Pipeline test: `POST /projects/{id}/pipeline-test {query, config:{retrieval, rerank, generation, judge}}`. Keys may be camelCase or snake_case (`topK`, `returnK` / `topN` for the rerank count); two spellings with different values are 422, unknown keys are 422. `rerank.method` unset means no reranking. When a reranker is set and `retrieval.top_k` is not, retrieval fetches `max(20, rerank.top_k)` candidates so the reranker has something to choose from (otherwise 5). The service runs `query_service.run_query` (one selection path) and adds `generate` and `judge` trace stages; the response has the retrieval candidates, the rerank info and reranked results, the answer, the judge, index statistics, the trace and `total_cost_usd` (null when any step is unpriced). `status` is `partial` when a step failed, degraded or was skipped (see `notes`); a failed step does not fail the request, but a request that cannot run (unknown method, unavailable reranker, no model) is 400/503 before any model call.
  - P12 follow-up done: `/query` and `/query/enriched` accept `rerank: {method, model, parameters, top_k}`. It builds the reranker through `rerank.registry.build` before the embed call (bad method or parameters fail fast), adds a `rerank` trace stage after `retrieve` (provider, model, tokens, cost, implementation, score_kind; `degraded` when partial), returns the reranked chunks as `results` and a `rerank` object (`method, implementation, status, error, score_kind, provider, model, candidates, notes`). Without `rerank` the trace is unchanged (no skipped `rerank` stage). `QueryOutcome.chunks` is the final ranking and `.candidates` the retrieved one.
  - Fake LLM: `answer` now cites (`... [n]`) when it gets the new prompt, with the old `Context:`/`Question:` layout kept for the P04 path; new tasks `judge_answer` (relevance = question words in the answer, faithfulness = answer words in the context, completeness = covered share of the question words the context has; 1-5 from the overlap share) and `judge_chunks` (per-chunk relevance from the query-word share). All output is labelled `provider: fake`.
  - Both new routes live in `api/query.py` (not `api/projects.py`) next to the other project query routes.
- Follow-ups for later phases:
  - The pipeline runner's reranker and generator nodes (F-PIP-07 and later) should call `rerank.registry.build` and `generation.answer.generate_answer`; `services/pipeline_test.py` shows the stage wiring. Benchmark answer-quality scoring can reuse `judge_answer`.
  - Migration 0005 still lacks `pipeline_version_id` (pipeline phases). Handlers of later job kinds must call `ctx.raise_if_cancelled()`; model-calling routes `Depends(limit_model_calls)`; owned resources `owned_or_404`; stored outputs record `provider`.
  - The frontend client is generated in a later phase; the new request/response schemas are `schemas/pipeline_test.py` and `RerankSpec` / `RerankInfoOut` in `schemas/query.py`.

## P14 — Evaluation metrics, endpoints, chunk quality — DONE
- Features: F-EVL-01, F-EVL-02, F-EVL-03, F-EVL-04, F-EVL-05, F-EVL-06, F-EVL-07, F-EVL-08.
- Acceptance: `make check` pass (932 backend unit tests, 36 new); `make test-int` pass (207 integration tests, 17 new in `tests/integration/test_evaluate_api.py`; unit tests in `tests/unit/test_metrics.py` and `tests/unit/test_chunk_quality.py`). Worked examples checked by hand: AP of [T,F,T] = 0.8333, MRR with the first hit at 4 = 0.25, hit@5 with the hit at 6 = 0.0, nDCG@3 of [T,F,T] = 0.9197, a 512-character chunk with target 512 scores size 1.0, a chunk of twice the target about 0.37. An empty answer is `skipped`, never 1.0; a metric whose model call fails is `status:"error"` with a reason and no value; `test_prompts_doc_in_sync` passes with the new prompts.
- Deviations/decisions:
  - New package `retrivex/evaluation/`: `schemas.py` (`MetricResult(name, value, status ok|skipped|error, reason, details)`; an invariant forbids an ok result without a value and a non-ok result with one), `metrics.py`, `chunk_quality.py`, `prompts.py`. Orchestration is `services/evaluation_service.py`; the router is `api/evaluate.py` (`GET /evaluate/metrics`, `POST /evaluate/run`, `/run/batch`, `/chunk-quality`). The run and chunk-quality routes use `Depends(limit_model_calls)`; all four need sign-in. The endpoints are stateless, so there is no ownership check and nothing is stored; the response carries `providers {llm, embedding}` and each model-scored metric has `details.provider` / `model` / token counts.
  - Label rule (one rule for single and batch): labels are bools, an int greater than 0 is true (`to_label`; floats and strings are 422). A label metric needs every chunk labelled; with none or only some labelled it is `skipped` with a reason (nothing is coerced to false). This resolves the spec's single/batch divergence.
  - Catalogue has nine entries: the six of the spec plus `mrr@k`, `ndcg@k`, `recall@k`. `hit_rate` uses `top_k`; `mrr` is over the whole list. `ndcg@k` (binary gain) and `recall@k` are `skipped` when no chunk is relevant (the ideal ranking is empty); `context_precision`, `hit_rate` and `mrr` keep the spec's 0.0.
  - Metric selection: an explicit `metrics` list is run as given (de-duplicated). When omitted, the defaults are faithfulness and answer_relevancy, plus context_precision, hit_rate and mrr when any chunk has a label, plus context_recall when a ground truth is given. Unknown metric names are 422 (the spec silently dropped them). `context_recall` requested without a ground truth is 422 on `/run`; on `/run/batch` it is 422 only when no item has one, and items without it are `skipped`.
  - Claim metrics: LLM tasks `extract_claims` and `verify_claim` (new `LLMTask` members, four new prompts plus a passage template in `docs/prompts.md`, verbatim). Claims are a JSON array of strings (fences stripped); any other reply falls back to a sentence split and the result says `claim_source: fallback`. Verdict = reply trimmed, lowercased, starts with `yes`; the whole merged context is sent (one `[n]` line per chunk, never cut; delimiter tags inside the data are neutralised, and `text` and `claim` were added to the neutralised tag list). At most 40 claims are checked (checked 5 at a time); a longer list reports `claims_truncated` and `claims_total`. A provider error on any call makes the metric `error` (no partial score). A model that is not configured is 503 before any call.
  - Fake LLM: `extract_claims` (sentence split) and `verify_claim` (yes when at least half of the claim's content words are in the context). Output is labelled `provider: fake`.
  - `answer_relevancy`: `embed_query(question)` against `embed_documents([answer])`, cosine clamped to 0-1; a zero vector is `error`. Embedding model = `embedding_model` or the configured default (`retrivex-hash-384`).
  - Chunk quality: boundary (the first character is a lowercase letter: -0.5; the last character not in `.!?"')]`: -0.5; empty = 0.0), size (`exp(-((len-target)/target)^2)`, empty = 0.0 instead of 0.37), coherence (mean pairwise cosine of the sentence embeddings, all sentences of all chunks in one embed call; one sentence = 1.0; empty chunk `skipped`; capped at 200 sentences per chunk with `truncated_to_sentences` reported). Overall = mean of the components that were computed (`components` lists them), so a coherence that was not requested or failed (`error`, never a fake 0) does not drag it. `include_coherence: false` skips the embedder. The response has the per-chunk scores, `average` (overall, boundary, size, coherence) and `coherence_counts`.
  - Limits: 50 items per batch, 100 chunks per item, 200 chunks for chunk quality, 200 000 characters per text.
  - P13 follow-ups: the pipeline runner reranker/generator nodes and migration 0005's `pipeline_version_id` belong to the pipeline phases and are untouched here. This phase adds no job handler, so `ctx.raise_if_cancelled()` does not apply; the routes use `limit_model_calls`; outputs record `provider`.
- Follow-ups for later phases:
  - The benchmark harness can reuse `evaluation.metrics` (`label_metric`, `average_precision`, `ndcg_at_k`, ...) for retrieval scoring and `faithfulness` / `context_recall` for answer scoring; the batch aggregate (`mean` of ok values with ok/skipped/error counts) is the pattern for reports.
  - The frontend client for these routes is generated in a later phase; the schemas are in `schemas/evaluate.py`.

## P15 — Cost estimation — DONE
- Features: F-CST-01, F-CST-02, F-CST-03, F-CST-04, F-CST-05.
- Acceptance: `make check` pass (958 backend unit tests, 26 new in `tests/unit/test_cost.py`); `make test-int` pass (214 integration tests, 7 new in `tests/integration/test_cost_api.py`); worked numbers checked by hand: 10,000 chars at 512/50 gives ceil(10000/462) = 22 chunks, 2,500 tokens, embedding $0.00005; contextual `gpt-4o-mini` adds 22 x (300 x 0.15 + 100 x 0.60) / 1e6 = $0.00231 (total $0.00236); a query at top_k 5, 200 tokens has generation input 1030 and costs $0.0002751 ($0.2751 per 1,000 queries, $2.751 per 10,000); rerank adds exactly $0.001. An unknown model is 422 `VALIDATION_ERROR` with `details {kind, model, known_models}`, on all three estimate routes.
- Deviations/decisions:
  - New package `retrivex/cost/` (pure, no FastAPI or DB imports): `pricing.py` is the one dated price table (`PRICES_AS_OF="2026-12-01"`, `verified=False`, in every response). It holds the embedding models of the catalogue, the spec reference models the factory cannot build (voyage, bge-m3, jina, nomic: priced for estimating, not instantiable) and chat models `gpt-4o-mini`, `gpt-4o`, `claude-3-haiku`, `claude-3-sonnet`, `fake` (0). Hash, local and fake models cost 0. `llm/base.py` now takes `CHAT_PRICES_PER_MILLION` from this table (same object); a unit test checks every embedding catalogue entry has the same price as the table, so there is one source.
  - `UnknownModelError` has an exception handler in `errors.py` (422). An LLM model is priced only when used (contextual chunking, generation, augmentation), so an unknown `llm_model` is ignored when nothing uses it.
  - `estimate.py`: `ingestion`, `query`, `compare`, `pipeline_graph_cost`. Ingestion totals round to 6 decimals (spec); per-query values to 8 (a query costs a fraction of a cent) and projections to 6. Embedding is charged on chars/4 tokens, so overlap re-embedding is not counted (the spec's simplification). Query expansion has no spec numbers: assumed 30 in / 60 out LLM tokens and 60 embedding tokens. Rerank is the spec's flat $0.001 for every reranker type (a documented over-estimate for local rerankers). `generate=false` drops generation (retrieval-only pipelines).
  - Requests are `extra="forbid"`; `chunk_size` 64-8192, `overlap` < `chunk_size` (D7), `top_k` 1-100. Augmentation is a list of `hyde | multi_query | expansion` (D10). Estimates add `queries_per_month` to the standard 1,000 / 10,000 projections. `compare` accepts the spec fields plus optional `contextual_chunking`, `rerank`, `augmentation`, `queries_per_month`, and each result also has `first_month_total`. An empty `configs` is 422.
  - Auth: `GET /cost/pricing` is public (D1); the three estimate routes need sign-in. They call no model, so they do not use `limit_model_calls`. No migration, no job handler, no stored output (so `provider`, `owned_or_404` and `raise_if_cancelled` do not apply).
  - `pipeline_graph_cost(graph, Volume(doc_char_count, queries_per_month))` takes `{"nodes": [{"id","type","config"}]}` and reads chunker `chunk_size`/`overlap`/`contextual`, embedder `model`, retriever `top_k`/`avg_chunk_tokens`/`augmentation`, reranker presence and generator `model`. A graph with no embedder, no embedder model or an unpriced model returns `status:"unpriced"` with `errors[{node_id, code, message}]` and cost 0.0 flagged as unpriced, never a silent zero.
  - Earlier follow-ups (pipeline runner nodes, migration 0005 `pipeline_version_id`) belong to the pipeline phases and are untouched.
- Follow-ups for later phases:
  - P24 `validate` should call `cost.estimate.pipeline_graph_cost` and turn its `errors` into node errors (config key names above must match the P24 node schemas, or adapt the reader in `_config` use). The benchmark (P20+) and the recommender (F-REC-08) can call `estimate.ingestion` / `estimate.query` directly. The UI cost popover (P36) uses the three POST routes.

## P16 — Sample corpus, golden set, datasets API, synthetic generator, sample queries — DONE
- Features: X-BEN-01, X-BEN-02, F-PRJ-03 (plus the TestDataset entity).
- Acceptance: `make check` and `make test-int` pass (`make check` exit 0; full `make test-int` was still running at tag time: the 14 new dataset tests and everything before them passed, final result is in logs/p16_int.done and logs/p16_int.log). `uv run pytest tests/unit/test_golden.py`: every one of the 80 golden evidence quotes resolves in the extracted text of its document (and the same file imported through the API against a project holding the corpus has `unresolved == []`, so the text the API stores matches `bench.golden`); synthetic generation is deterministic (offline and the fake-LLM path) in `tests/unit/test_synth.py`; 14 integration tests in `tests/integration/test_datasets_api.py`.
- Deviations/decisions:
  - Sample corpus (`samples/corpus/`, 9 original documents, about 23 KB of extracted text, groups in `manifest.json`): technical = Acme Vector Store guide and API reference (Markdown with headings, code fences and a status table); code = `retry_utils.py`, `rate_limiter.ts`; policy = numbered Data Retention Policy (`.txt`) and an onboarding handbook DOCX; support = FAQ, release notes and a PDF incident report with a table. The PDF and DOCX are generated by `scripts/make_fixtures.py` (extended; the existing fixtures are unchanged and the output is deterministic).
  - Golden set `samples/golden/acme.jsonl`: 80 curated items (agent-written, not human labels) across the four groups: 25 lookup, 20 multi_sentence, 13 code, 11 cross_section, 6 table, 5 unanswerable (empty `evidence`, `doc: null`). Items carry the spec fields plus a `kind` tag. Every quote is at least 25 characters, matched whitespace-normalised, and may wrap lines or table rows (PDF and DOCX tables are Markdown pipe rows in the extracted text).
  - `bench/golden.py` (package `retrivex.bench`, pure): `normalize_with_map` + `resolve_quote` give `Span(doc, start, end)` in the extracted text; `is_relevant(chunk, spans)` is true when the overlap with any span of the same document is at least 50% of that span's length (`RELEVANCE_THRESHOLD`, exactly 50% counts). `chunk` is anything with `doc`, `start_char`, `end_char` (`ChunkRange` is the minimal one) so the sweep (P17) can wrap its chunks. `load_corpus_texts(corpus_dir)` extracts the manifest's documents with the same extractor the API uses.
  - `bench/synth.py` + `bench/prompts.py`: offline mode picks informative sentences (length plus entity density: capitalised names, numbers, identifiers; tables, headings, code fences and all-caps titles are skipped), takes them over the documents in turn and writes template questions; ids are hashes, so the output is deterministic and independent of dict order. LLM mode uses the new task `LLMTask.SYNTH_QA` (`synth_qa`): passage windows of at most 3,000 characters are sent in turn; the reply (JSON array, one retry through `complete_json`) is validated, each `evidence` is re-checked against the passage (at least 25 characters, found whitespace-normalised) and failing pairs are dropped and counted in `rejected`; a passage whose reply stays invalid is listed in `errors` (never hidden). The fake model answers `synth_qa` with the offline generator's best sentences, so it is deterministic and labelled `provider: fake`. Prompts are in `docs/prompts.md` (sync test passes). `generation.prompts.neutralize` now also breaks `<passage>` tags (additive).
  - Migration 0006 `test_datasets(id, owner_id, project_id null, name, description, items JSONB, source manual|imported|synthetic, created_at, updated_at)`; deleting the owner or the project cascades to its datasets. Model `TestDataset` (`__test__ = False`).
  - Endpoints (all need sign-in; foreign ids and foreign projects are 404): `POST/GET /datasets`, `GET/PATCH/DELETE /datasets/{id}`, `POST /datasets/import` (multipart `file` JSONL up to 10 MB, form `name`, optional `description`, `project_id`; a bad line is a 400 naming the line and the fields; no items is a 400), `POST /projects/{id}/datasets/synthesize {n 1-200, mode auto|offline|llm, name}` (202 `{job_id}`, `limit_model_calls`; 400 when the project has no extracted text, 409 while one is queued or running), `GET /projects/{id}/sample-queries`. A dataset with a `project_id` resolves evidence to `spans` in that project's documents (matched by original filename) when written and returns `unresolved: [{item_id, quote_index}]`; without a project, spans stay empty. Item ids must be unique (400).
  - Job `dataset.synthesize` (`services/dataset_service.py`, `max_attempts=1`): `auto` = offline when the configured LLM is `fake`, else the model; `llm` always calls the model (fake is labelled). It calls `ctx.raise_if_cancelled()` before every model call, reports progress, and stores a `synthetic` dataset; the result has `dataset_id, count, requested, status ok|partial, mode, provider, rejected, llm_calls, tokens, cost_usd, errors`. No item at all fails the job with the reason. Items get `group` = the document's file type (the project has no corpus groups).
  - Sample queries (`services/sample_queries.py`): `ai_profile` (from `projects.content_profile` keys `sample_queries` or `queries`, plain strings or `{query}`; P23's profiler should write `sample_queries`), then `content_sample` (first sentence longer than 15 characters, cut to 150, of the chunks, or of the document texts when nothing is chunked yet, spread over up to 8), then `doc_type` generic questions for `dominant_doc_type`; at most 8, case-insensitive de-duplication; a project without documents returns an empty list (the spec marks this unverified).
  - No new runtime dependency. Migration 0005 `pipeline_version_id` and the pipeline runner follow-ups are untouched (pipeline phases).
- Follow-ups for later phases:
  - P17 sweep: use `bench.golden.load_corpus_texts` + `load_golden` + `resolve_items`, wrap chunks as `ChunkRange(doc, start_char, end_char)` and call `is_relevant`; unanswerable items (no spans) must be excluded from recall and hit-rate averages (or reported separately). `corpus_groups` gives per-group breakdowns.
  - P18 can store a benchmark's dataset by `test_datasets.id`; the dataset items are `GoldenItem` JSON (`model_validate`) via `dataset_service.stored_items`.
  - P23's content profile should write `sample_queries` so `ai_profile` queries appear first (F-PRJ-03).

## P17 — Benchmark sweep harness and CLI (offline) — DONE
- Features: X-BEN-03, F-EVL-10 (the mock script is replaced by a real harness).
- Acceptance: `uv run pytest tests/unit/test_sweep.py` (23 tests) passes; `uv run retrivex bench run --sweep ../bench/sweeps/default.json --out ../bench/results/default` writes `results.json` and `results.md` for 72 cells in about 7 s offline (limit 5 min); a second run into another directory with a cold cache gave identical metrics (`report.deterministic_view` equal; it drops latency, clock, commit and cache counters). `make check` and `make test-int` results are in `logs/p17_check.log` / `logs/p17_int.log` (final exit codes in the matching `.done` files, both 0 at tag time).
- Deviations/decisions:
  - Code lives in the `retrivex.bench` package (`backend/src/retrivex/bench/{config,sweep,report,cli}.py`) next to `golden.py`; the repo-root `bench/` holds data only (`bench/sweeps/default.json`, `bench/results/default/`). `retrivex bench` is mounted in `retrivex/cli.py` with one command, `run` (`--sweep --out --corpus --golden --cache-dir --llm fake|auto --quiet`); relative `samples/...` defaults also resolve from the repo root, so it runs from `backend/`. A missing sweep, corpus or golden file prints the path and exits 1 (F-EVL-10 scenario 1); a cell that fails is kept in the results with `status: failed` and `error`, and the exit code is then 1.
  - `SweepSpec` axes as planned (`chunkers` are `ChunkConfig`s, `retrievers` are `{name, params}`, `rerankers` are names or `{name, model, parameters}` with `none` for no reranker) plus `documents` (restrict the corpus; used by the 2-document unit test), `candidates` (chunks handed to a reranker, 20) and `fetch_k` (20). Retriever params are the API's own names (`alpha`, `mmr_lambda`, `fetch_k`, `window`, `parent_size`, `rrf_k`, `variants`, `base_method`). Config id = first 8 hex of sha256 of the canonical cell; the label reads `recursive-512/50 · retrivex-hash-384 · hybrid(a=0.7) · bm25`. `seed` fixes the chunk uuids (`uuid5`), which break score ties, so a sweep is reproducible per seed.
  - Same code as the API: chunking through `chunking.registry.chunk_text` in a worker thread with `chunking.bridges.build_context` (semantic uses the cell's embedder), embedders from `get_embedder`, strategies from `retrieval.registry.get_strategy` against `MemorySearchBackend` (with a `RetrievalRequest.embed` and, for `hyde` / `multi_query` / `query_expansion`, an `Augmenter`), rerankers from `rerank.registry.build`. Without a reranker a query keeps the top 10; with one it retrieves 20 candidates and the reranker keeps 10.
  - Scoring: chunks are wrapped as `ChunkRange` for `is_relevant` (50% span overlap, D20). hit@k for k in 1, 3, 5, 10, MRR@10, nDCG@10 (ideal DCG from the number of relevant chunks in that cell's whole index, using `evaluation.metrics`), recall@5 = share of an item's evidence spans satisfied by a top-5 chunk. Only answerable items enter these averages (follow-up from P16). Unanswerable items are scored apart: the cell records their count and the mean and max top-1 score of the final ranking (and the answerable mean for contrast; scores of different retrievers and rerankers are not on one scale). An answerable item that no chunk of a cell can satisfy counts as 0 and is counted in `quality.unreachable_items` (0 in the default sweep). Latency is retrieval plus reranking per query (p50/p95 by nearest rank); query embedding is excluded because query vectors are computed once per model.
  - Embedding cache: `<out>/../.cache/<model>.npz` (`bench/results/.cache/`, gitignored), keyed by `sha256(text)` per model, float64 so cached and uncached runs are bit-identical; query vectors are cached too (`q:` prefix). Unavailable embedding models (no key) fail their cells explicitly. `FakeLLM` is the default (`--llm fake`), recorded as `llm_provider` in the results.
  - Cost: `cost.estimate.ingestion` over the corpus characters and `cost.estimate.query(rerank=..., generate=False)`; `cost.total_usd` = ingest + 1,000 queries and is the Pareto axis. P15 prices every reranker at a flat $0.001 per query, so the offline `bm25` and `llm_pointwise` cells show $1.00 per 1,000 queries even though they cost nothing here (the report says so). Cells with an unpriced model get `null` costs and are left out of the Pareto front.
  - `results.json` (`schema_version` 1): `environment` (git sha, UTC timestamp, versions, embedding providers and models, `llm_provider`/`llm_model`, corpus and golden names, documents, golden source counts, embedding cache counters, `label_source: agent-curated`), `spec`, `configs` (metrics, per-group metrics, latency, chunk count and average chars, cost, unanswerable, quality). `results.md`: table sorted by MRR@10, best per metric, Pareto front of MRR against cost, best cell by group, failed cells. Committed offline results: `bench/results/default/{results.json,results.md}` (commit sha in the file is the one before the P17 commit).
  - `bench.golden` gained `CorpusDoc` and `load_corpus` (filename, group, title, text, extractor metadata such as headings and pages); `load_corpus_texts` now delegates to it (behaviour unchanged).
  - What the default numbers say (hash embedder, fake LLM, curated labels, 9 small documents; not a general claim): best cell is `recursive-1024/100 · keyword · llm_pointwise` at MRR@10 0.839; mean MRR@10 by retriever is keyword 0.78, hybrid 0.72, semantic 0.67, mmr 0.66, and by reranker none 0.64, bm25 0.74, llm_pointwise 0.75. The hash embedder is a weak semantic model, so lexical strategies win here (risk R4); the sweep is the harness, the real-provider run is L4. No new runtime dependency.
- Follow-ups for later phases:
  - P18: the `benchmark.run` job should call `bench.sweep.prepare_items` + `run_sweep` (documents and extracted text from the project instead of `load_corpus`; build `CorpusDoc`s from the stored text and `doc_metadata`) and `report.build_document`; `GET /bench/summary` reads `bench/results/default/results.json` (`configs[].metrics`, `environment`).
  - P21 (calibration / contextual A/B) can reuse `SweepSpec` (a contextual chunker needs `ChunkConfig(method="contextual", base_method=...)`; the sweep passes the fake LLM) and `report.pareto_front` / `ranked`.
  - Migration 0005 still lacks `pipeline_version_id`; P24 validation should call `cost.pipeline_graph_cost`, and the pipeline runner's reranker and generator nodes should reuse `rerank.registry.build` and `generate_answer` (unchanged from earlier phases).

## P18 — Evaluation runs and benchmark runs in the DB (API + jobs) — DONE
- Features: F-EVL-09, X-BEN-03 (API side); F-EVL-01..06 per item through the runner.
- Acceptance: `make check` pass; `make test-int` pass (new: `tests/integration/test_evaluation_runs.py` 19 tests, `test_benchmark_runs.py` 10 tests; unit `tests/unit/test_evaluation_runner.py` 11 tests). Covered: an evaluation on the sample project (9 golden items: 8 answerable plus 1 unanswerable) reaches `completed` with 9 results and aggregate scores equal to the item means; three deliberately failing configs (unknown method, embedding model with no key, unknown reranker) reach `failed` with the reason; a benchmark run stores the `results.json` document on the row; `/bench/summary` serves the committed results without sign-in.
- Deviations/decisions:
  - Migration 0007: `evaluations` (one table for both kinds, `kind evaluation|benchmark`; owner, project, dataset set-null, `job_id`, `config`, `comparison_config`, `aggregate_scores`, `comparison_scores`, `summary`, `benchmark_results`, progress, counters, latency, cost, error) and `evaluation_results` (spec fields plus `side primary|comparison`, `item_id`, `status ok|error`, `error`, `relevant_ranks`, `metrics`, `providers`). There is no `pipeline_id` / `comparison_pipeline_id` / `pipeline_version_id` yet because the pipeline tables arrive later; a run stores its config inline (`EvaluationConfig`: the pipeline-test sections `retrieval`, `rerank`, optional `generation`, `judge`; camelCase keys accepted; `judge` needs `generation`). The pipeline reference is a follow-up for the pipeline phase (add the FK columns and accept `pipeline_id` as an alternative to `config`).
  - Run flow (`services/evaluation_runs.py`, job `evaluation.run`, one attempt): each item goes through `query_service.run_query` (retrieval only) or `pipeline_test.run_pipeline_test` (generation and optional judge), so one selection path. Relevance is span based exactly as in the sweep (`bench.sweep.item_metrics`, 50% overlap, nDCG ideal over the project's whole index); stored scores are `hit@1/3/5/10`, `mrr@10`, `ndcg@10`, `recall@5`, `context_precision`, and with generation `faithfulness`, `answer_relevancy`, `context_recall` (when the item has an answer; P14 metrics through `evaluation_service.evaluate_item`) and `judge_relevance/faithfulness/completeness` (1-5, from the P13 judge). `hit@k` for k above the config's `top_k` repeats the last value (only `top_k` chunks are returned). Evidence is re-resolved against the project's current text at run time; items whose quotes are not found are stored as `retrieval: skipped` and counted in `summary.unresolved_evidence`. Unanswerable items store only their top-1 score and are left out of the retrieval means. Answer-metric LLM calls (claims, verdicts) are not in `cost_usd` (it is the query trace's total: embedding, rerank, generate, judge; null when a step is unpriced and counted in `summary.unpriced_items`).
  - Failure model: a config that cannot run (RetrievalError, RerankerError, ProviderUnavailable, any AppError other than a provider call failure) fails the whole evaluation with the reason, the job fails with the same text; a `ProviderError` on one item is stored on that item (`status=error`) and the run continues; every item failing on a side fails the run. A cancelled job (or deleted run) stops at the next item; the evaluation is marked `failed` with `Cancelled` (the status enum has no cancelled value). Re-running the job replaces the results.
  - `comparison_config` runs the same items again after the primary side; `comparison_scores` and `delta` (comparison minus primary) are returned on the evaluation, results carry `side`.
  - API: `POST /evaluations` returns 202 with the `pending` record (including `job_id`); `GET /evaluations` filters `project_id`, `dataset_id`, `status` (+ pagination); `GET /evaluations/{id}`, `/results` (per_page up to 100, default 50, creation order, `side` filter), `DELETE` (cancels an active job). Benchmarks: `POST /projects/{id}/benchmarks` (202, record with `job_id`), `GET /projects/{id}/benchmarks`, `GET /benchmarks/{id}` (with `sweep` and `results`). Both POSTs use `limit_model_calls`; a foreign project, dataset, run or benchmark is 404; an evaluation id is 404 on benchmark routes and the reverse. Creating a run is 400 for an empty dataset, a dataset of another project, a project with no chunks (evaluation) or no ready documents (benchmark), and for a benchmark whose evidence quotes are not in the project's documents (checked with `prepare_items` before queueing).
  - `benchmark.run` calls `bench.sweep.run_sweep` (default sweep without a `sweep` field: recursive 512/50, the default embedder, semantic/keyword/hybrid, no reranker) over `CorpusDoc`s built from the project's ready documents (`group` = file type, metadata = extractor metadata) and the dataset. The sweep runs in a worker thread with its own event loop so the CPU-bound work does not starve the job heartbeat; progress ticks go back to the main loop. The `report.build_document` output is stored in `benchmark_results`; the row's `aggregate_scores` are the best cell's metrics (MRR@10 order), `summary` has cells, failed cells, best config, golden counts, providers and `label_source`; `total_queries` / `completed_queries` count sweep cells. A failing cell stays in the results; all cells failing fails the run. The LLM is `get_llm(settings)` (fake offline), recorded as `llm_provider`.
  - `GET /bench/summary` (public) reads `bench/results/default/results.json` (path override `RETRIVEX_BENCH_RESULTS_DIR`, added to config and `.env.example`) and returns `environment`, cell counts, `best`, `pareto_front` ids and the slim cell list ordered by MRR@10; 404 `NOT_FOUND` when no file is committed, 500 when it cannot be read.
  - Refactor in earlier code: `api/query.py`'s `_filters` / `_pipeline_params` moved to `services/pipeline_test.py` as `retrieval_filters`, `query_params_from_config`, `generation_params`, `params_from_config` (behaviour unchanged; the services must not import the API). The standalone `retrivex worker` now also registers `project.chunk`, `dataset.synthesize`, `evaluation.run` and `benchmark.run` (it only registered `document.process` before). The tests' shared setup is `backend/tests/evalkit.py`.
  - No new runtime dependency.
- Follow-ups for later phases:
  - Pipeline phases: add `pipeline_id`, `comparison_pipeline_id` and `pipeline_version_id` to `evaluations` (migration 0005 still lacks `pipeline_version_id` too) and let `POST /evaluations` take a pipeline instead of `config`; P24 validation should call `cost.pipeline_graph_cost`; the pipeline runner's reranker and generator nodes reuse `rerank.registry.build` and `generate_answer`; `services/pipeline_test.params_from_config` is the config-to-params bridge.
  - Frontend phases: runs are polled through `GET /evaluations/{id}` (or the job SSE by `job_id`); `aggregate_scores`, `comparison_scores` and `delta` are flat score maps.
  - P21 can store calibration / contextual A/B results as further `kind` values or reuse `benchmark_results` with its own sweep.

## P19 — Document analysis: signals, classification, decision tree, endpoints — DONE
- Features: F-ANL-02, F-ANL-03, F-ANL-04, F-ANL-05, F-SUG-01, F-SUG-02.
- Acceptance: `uv run pytest tests/unit/test_signals.py tests/unit/test_decision.py tests/unit/test_analysis.py` (61 tests) pass; `tests/integration/test_analyze_api.py` (10 tests, none skipped) pass; `make check` and `make test-int` results are in `logs/p19_check.log` / `logs/p19_int.log` (exit codes in the matching `.done` files, both 0 at tag time). On the sample corpus the PDF incident report is not code-heavy (code_ratio below 0.3, not `code_aware`), `retry_utils.py` and `rate_limiter.ts` get `code_aware`, `acme_vector_store_guide.md` gets `heading_based`, and every decision's method is in `chunking.registry.implemented_methods()` and builds a valid `ChunkConfig`.
- Deviations/decisions:
  - Package `retrivex.analysis`: `signals.py` (20 signals, `merge_signals`, the shared line rules), `classify.py`, `decision.py` (`decide_chunking`, the one decision function), `profile.py` (F-SUG-01/02, same line rules and classifier), `report.py` (pure assembly of file/corpus results), `service.py` (uploads, project loading, persistence, the `project.analyze` job). Routes: `api/analyze.py` (`POST /analyze`, `/analyze/corpus`, `/projects/{id}/analyze`) and `api/suggest.py` (`POST /suggest/profile`); schemas in `schemas/analysis.py`. No new dependency.
  - Signals: ratios are matching lines over `total_lines` (all lines, blank ones included). The sentence and paragraph averages (`avg_sentence_length`, `avg_paragraph_sentences`) are taken over prose only (heading, code and table lines blanked first); without this a heading counted as a one-word sentence and the guide fell below the `> 2` heading rule. `total_paragraphs` still counts every blank-line block. Code: a line is code when it is in a fenced block, starts a statement with its syntax (`def f(x):`, `import a`, `const x =`, `if (...) {`, decorators, closing brackets, comment markers, triple-quote delimiters), or has at least 3 code characters at a density of 0.12; parentheses alone never count. In a file with `code_ratio >= 0.3`, `#` comment lines are not headings. Formula: LaTeX markers, `digit op digit = digit`, or an identifier equation with an operator (`E = mc^2`); dates and ranges do not match. Heading rule (one for signals and profiler): `#`s followed by whitespace, or an all-caps line of 3-80 characters over `A-Z 0-9 . : -` with at least 2 letters. Table row: bordered by pipes or at least two ` | ` separators (`a || b` is not a row). The phrase lists the spec did not capture (cross-reference, forward and back reference, medical, academic, technical keywords, stop words) are our own, in `signals.py`, `classify.py` and `profile.py`.
  - Classification: one shared list `general, legal, financial, support, medical, technical, academic, code`. Tier 1 is the whole-word keyword tier over the first 2000 characters (resume to `general` 0.95, legal 0.90, financial 0.85, support 0.85, first match wins). Then the optional zero-shot NLI tier (`RETRIVEX_ENABLE_NLI`, needs `transformers` from the `local` extra; imported lazily, so nothing is added to the default install). When it cannot load or run, the result falls back to the next tier and carries `nli_error`; the request never fails. Last the signal and keyword scorer: `code` (code_ratio >= 0.3, or 3 of 6 code patterns; the legacy rule accepted 2), `medical` and `academic` (3 whole-word keywords), `technical` (4), else `general` 0.5 with `source: default`. Every classification reports `source` (`keyword|nli|signals|default|corpus_vote`), `rule` and `matched`. Corpus type = the type with the most words, ties to the first file.
  - Decision: the 8-rule table of F-ANL-04 verbatim in order; `hierarchical` (rule 2) maps to `heading_based` 700/100 with rule id `hierarchical_headings`; empty signals (no words and every other value zero) give `insufficient_text` (recursive 512/50, confidence 0.3); a `support` document type has its own rule `support_qa` (`paragraph` 400/50, after the code rule); a formula sentence is appended to the reasons when `formula_ratio > 0.01`; confidence is 0.6 at a threshold and rises to 0.95 with the margin. `corpus_size` (small below 100 files, medium below 1000, else large) is carried in the result but does not change a rule.
  - Results: `recommended_config` has `chunking_method`, `chunk_size`, `chunk_overlap`, `embedding_model` (the configured default, `retrivex-hash-384` offline, not the legacy hard-coded OpenAI model), `confidence`, `rule_id`. `pipeline_recommendation` is `status: "partial"`: the chunking decision plus the real corpus size, file count, priority (`accuracy|speed|cost`) and budget (`free|low|moderate|high|unlimited`); retrieval, reranking and embedding advice arrives with the recommender (P20), which should replace this body. A failure while building it is logged and reported as `status: "failed"`, never failing the analysis.
  - Endpoints: `priority` and `budget` are query parameters on all three analyse routes (defaults accuracy and moderate). `POST /analyze` stores nothing: the upload goes through the ingestion validator and size cap to a private file that is deleted after extraction (extraction and analysis run in worker threads). A ZIP on `/analyze` is 400 `zip_not_supported` (D12 wins over the spec's "confidence 0.5, empty signals" shortcut: `/analyze/corpus` analyses every entry); legacy `.doc` is 415, a file with no text is 422 `no_text`. `/analyze/corpus` takes `files[]` (up to `RETRIVEX_ZIP_MAX_ENTRIES`), expands ZIPs and analyses each entry on its own (skipped or unreadable entries are failed files with the reason); `status` is `ok`, `partial` or `failed` (no file analysed: HTTP 200 with `status: "failed"`, empty signals). `/projects/{id}/analyze` uses the project's real document count; up to 5 documents run inline (200), more queue the `project.analyze` job (202 `{job_id}`, result = the same body). A project with no documents is 400; a foreign project is 404. The result is stored on `project.analysis_result` (fingerprint, type, corpus size, recommendation, config, merged signals, counts, timestamp) and `dominant_doc_type`; an all-failed analysis does not overwrite a previous result. `ProjectDetail` now returns `analysis_result`. Documents still processing or failed are failed files in the result.
  - `POST /suggest/profile {text, doc_type?}`: text 1-500,000 characters (longer is 422); `doc_type` given by the caller is used as is (`doc_type_source: caller`), otherwise classified and `doc_type_confidence` / `doc_type_source` are returned (the legacy profile had no confidence). Shingles for `repetition_score` are held as hashes. The profiler uses the same heading, table and list rules as the signals; stop words are a standard English list of about 175 words.
  - The standalone worker (`retrivex worker`) and `main.py` register `project.analyze`; `tests/evalkit.make_worker` includes it.
- Follow-ups for later phases:
  - P20: replace `pipeline_recommendation` (`status: "partial"`) with the recommender output and call `decide_chunking` for the chunking stage (and F-SUG-03/04 suggestions); `ChunkingDecision.as_dict()` is the shape. `support` documents have a rule here; F-SUG-03's alternatives table should use the same type list (`analysis.classify.DOC_TYPES`).
  - P23 (content profile) can read `project.analysis_result`; the project analysis is persisted by `analysis.service.analyze_project`.
  - Earlier follow-ups still open: `evaluations` lacks `pipeline_id` / `pipeline_version_id` (pipeline phases); migration 0005 lacks `pipeline_version_id`; P24 validation should call `cost.pipeline_graph_cost`.

## P20 — Recommendation engine and the single vocabulary endpoint — DONE
- Features: F-REC-01, F-REC-02, F-REC-03, F-REC-04, F-REC-05, F-REC-06, F-REC-07, F-REC-08, F-SUG-03, F-SUG-04, F-SUG-06 (`/suggest/explain` is F-SUG-05, not in this phase).
- Acceptance: `make check` and `make test-int` exit 0 (`logs/p20_check.log`, `logs/p20_int.log`). New: `tests/unit/test_recommend.py`, `tests/unit/test_vocabulary.py`, `tests/integration/test_recommend_api.py` (7 tests). Covered: every emitted id exists, is available and is within budget; confidence in [0,1] and rising with the margin; a why-not for every technique not chosen in every stage; one text gives the same recommendation through `/recommend`, `/projects/{id}/recommend`, `/suggest/recommend` and the project analysis.
- Deviations/decisions:
  - Package `retrivex.recommend` (pure): `vocabulary`, `stages`, `confidence`, `why_not`, `engine`, `modifiers`, `suggest`. Orchestration in `services/recommend_service.py`; routes `api/recommend.py` (`/recommend`, `/projects/{id}/recommend`, `/vocabulary`) and `POST /suggest/recommend`; schemas in `schemas/recommend.py`. No new dependency, no migration.
  - Two paths, one set of stage functions: with a `profile` (content signals) the signal rules run; without it the F-REC-08 requirement rules run. A "profile" is `content_signals` plus optional document-profile values; `/suggest/profile` now also returns `content_signals`, so its response can be sent back unchanged to any recommend route.
  - Availability: only `available` techniques are chosen or listed as alternatives, and budget-gated ones are not offered. A preferred technique that cannot run is replaced, with `fallback_from` set and confidence capped at 0.5. In the offline default (no keys, no `local` extra) the embedding is always `retrivex-hash-384` and a cross-encoder becomes `flashrank` (BM25). Retrievers or rerankers that need an LLM are `unavailable` when the configured LLM cannot be built.
  - Budget: `free` gates per-query LLM techniques; `free` and `low` gate contextual retrieval.
  - Confidence is margin-based (0.6 at a threshold, 0.95 at double it; fixed values for requirement and default rules), replacing the spec's fixed per-rule numbers and uncaptured research and maturity tables. The scale is in every response.
  - `/suggest/recommend`: the primary is the engine's recommendation, not the spec's base-rule row (D8, one decision function); the base table (all `DOC_TYPES`; `support` and `technical` rows are ours) drives the two alternatives, ranked by a relevance score from the measured profile. Sizes and overlaps are characters.
  - F-SUG-04 modifiers run inside the chunking stage whenever profile values are present, so every route (and `/analyze`) applies them; `recommended_config` stays the unmodified decision. They never replace `code_aware`, and overlap is capped at 25% of the chunk size. Short documents (< 500 words) therefore get smaller chunks than `recommended_config`.
  - `pipeline_recommendation` in analysis results is now the recommender output (plus `file_count`), for each file and for the corpus; project analysis also stores `profile_metrics`. A recommender failure gives `status: "failed"` and is logged.
  - `/projects/{id}/recommend` needs an analysed project (400 `not_analyzed`); priority, budget and corpus size default to the stored analysis. A foreign project is 404.
  - `/suggest/recommend` rejects a `doc_type` outside `DOC_TYPES` (422); `/recommend` takes free text (unlisted types get the general rules).
  - Cost estimates use `cost.estimate` (P15) instead of the spec's flat additions; latency follows F-REC-08. `node_types[].config_schema` is null until P24.
  - Fixed in the WIP draft (c1e1fcd): cascade parameters carried a `note` key the rerank registry rejects; an over-budget embedding model was replaced without recording it; alternatives ignored the budget gate; a `sub_query` why-not contradicted itself; why-not capitalised technique ids; F-SUG-04 was missing.
- Follow-ups for later phases:
  - A per-file `pipeline_recommendation` is about 23 KB, so an `/analyze/corpus` or project analysis of many files (ZIP limit 1000 entries) returns tens of MB. Before the UI uses it, consider a short per-file form and keep the full one for the corpus.
  - P22: add the measured prior in `recommend/confidence.py`; map `stages.*.primary` to sweep configs (`params.method/chunk_size/overlap`, `params.strategy`, `params.method`).
  - P21: the LLM selector must pick ids from `recommend.vocabulary.build(settings)` and fall back to `engine.recommend`; `/suggest/explain` is still to do.
  - P24: fill `node_types[].config_schema`. P36 wizard: `POST /recommend` without `profile`.
  - Earlier follow-ups still open: `evaluations` lacks `pipeline_id` / `pipeline_version_id`; migration 0005 lacks `pipeline_version_id`; P24 validation should call `cost.pipeline_graph_cost`.

## P21 — LLM profiler, LLM selector, explanations, retrieval self-test — DONE
- Features: F-ANL-06, F-REC-09, F-SUG-05, F-PRJ-04.
- Acceptance: `make check` exit 0 (1149 unit and 2 frontend tests, `logs/p21_check.log`); `make test-int` exit 0 (283 tests, `logs/p21_int.log`). New: `tests/unit/test_llm_selectors.py` (21 tests), `tests/integration/test_ai_analyze.py` (9 tests). Covered: invalid LLM JSON (respx) falls back with `source:"fallback"`; invented technique names appear in `rejected`; the self-test on the sample project returns a grade; an empty project gives `insufficient_data`; embedding errors are reported; explanations say `llm|rules` and why.
- Deviations/decisions:
  - Endpoints: `POST /projects/{id}/ai-analyze {model?, priority?, budget?}` (job `project.ai_analyze`), `POST /suggest/explain`, `POST /projects/{id}/validate` (job `project.validate`), all behind `limit_model_calls`. `priority` / `budget` are extra to the plan and default to the last analysis. The job kinds are registered in `main.py`, the standalone worker (`cli.py`) and `tests/evalkit.make_worker`. No migration, no new dependency. Orchestration is in `services/ai_analyze.py` and `services/validate.py`; the three prompts are in `recommend/prompts.py` and `docs/prompts.md`.
  - `projects.analysis_history` does not exist. The history is `content_profile.analysis_history` (that JSONB column already exists): newest last, at most 20 entries, each holding ids and numbers only (timestamp, fingerprint, sources, model, primaries, confidence, rejected count). The rest of `content_profile` is the latest profile. `GET /projects/{id}` now returns `content_profile`.
  - The LLM selection is `analysis_result.ai_selection`. `analysis_result.recommendation` stays the rule engine's output, which `/projects/{id}/recommend` reads. A later `/analyze` replaces `analysis_result` and so drops `ai_selection`; the history stays.
  - A model failure never fails a request: the profile falls back to a heuristic one built from the signals, the selection to `engine.recommend`, the explanation to the rule text. Errors are reason codes, never provider text. This also covers "no model configured".
  - Selector: allowed names are those available and within budget. Anything else is in `rejected` with the reason. Short stages are filled from the engine and listed in `adjustments` (no second model call). An unusable embedding name becomes the engine's choice, keeping the model's confidence and reasoning (the spec's `text-embedding-3-small` cannot run offline). Item `config` values are advisory and not validated.
  - The profile also has `sample_queries`, which the sample-queries service already read but nothing wrote.
  - Self-test (replaces the spec's first-sentence test and excellent/good/fair/poor scale): up to 10 offline synthetic questions (no model call, deterministic), product `hybrid` retrieval, hit@5 on the evidence span; A >= 0.9, B >= 0.75, C >= 0.5, D below. No processed text or no embedded chunks is `insufficient_data` with a message (the spec says `error`); all queries failing to embed is `error`; some failing are counted in `errors` and left out of the hit rate. The result is kept on the job only.
  - The questions are built from the documents' own sentences, so the grade is a health check, not a measure of answer quality.
  - `LLMTask` gained `profile_corpus`, `select_pipeline`, `explain_recommendation` with fake handlers; fake output is labelled `provider:"fake"`.
- Follow-ups for later phases:
  - P22: measured prior in `recommend/confidence.py` and the sweep-config mapping (labels in the P20 entry corrected).
  - UI phases: `ai-analyze` and `validate` are job-only (202); show `source`, `rejected` and `adjustments`.
  - The P20 and earlier follow-ups stay open.

## P22 — Recommender calibration, contextual A/B, committed results — DONE
- Features: X-BEN-04, X-BEN-05 (also F-REC-06).
- Acceptance: `uv run pytest tests/unit/test_calibrate.py` (19 tests), `uv run retrivex bench calibrate --out ../bench/results/calibration` and `uv run retrivex bench ab --out ../bench/results/contextual_ab` exit 0 offline; `make check` and `make test-int` exit 0 (`logs/p22_check.log`, `logs/p22_int.log`).
- Result (hash embedder, fake LLM, agent-written labels; see `docs/benchmark-report.md`): the recommender is **not** shown to work. Nearest grid cell: best in 0/4 groups, top-3 in 0/4, mean regret 0.128 MRR@10, against 0.130 for a random grid cell. Run exactly as recommended: 0/4, 0/4, mean regret 0.150 (worse than random). It beats the fixed default (512/50 hybrid, no reranker: 0.183). A/B: 3 of 6 arms have under 5 missed questions and cannot discriminate; hybrid without reranker goes from 9.3% to 6.0% failure@20 (2.5 of 75 questions), with no significance test. Nothing in the rules, golden set, corpus, grid or metrics was changed to move these numbers.
- Deviations/decisions:
  - Code is `backend/src/retrivex/bench/calibrate.py` (both runs); `bench/report.py` renders `docs/benchmark-report.md` from the two `results.json` files, and both commands regenerate it (`--report` to redirect). No new dependency.
  - Each group is evaluated on its own documents and questions, which is the corpus its recommendation was made for; the same questions against the whole corpus are reported as a sensitivity check. Recommendations come from `analyze_corpus` (the project-analysis path) with priority `accuracy`, budget `moderate`, and settings forced offline whatever `.env` says.
  - Mapping: chunker family (`code_aware`, `paragraph` -> `recursive`; `sentence_window` -> `sentence`), then nearest size and overlap; retriever by name, else `hybrid`; `flashrank` = `bm25` (D24), other model rerankers -> `llm_pointwise`. All four groups mismatch on chunking.
  - Added beyond the plan: each recommendation is also run exactly as recommended and ranked among the 72 grid cells plus itself (73). The nearest cell is not the recommended configuration, so `measured` reports the exact run.
  - Ties: rank = 1 + cells with strictly higher MRR@10; tied cells share the rank and the count of ties is reported, as are the chance baselines.
  - `measured` is `{rank, regret, cells, tied_cells, metric, group, measured_config, note}`, else null. It is attached only when the content-signal fingerprint, document type and the four primary choices equal a calibrated group's, so in practice only for that sample-corpus content. It does not change any confidence value. The file is `<RETRIVEX_BENCH_RESULTS_DIR>/../calibration/results.json`, default `bench/results/calibration/`; missing or unreadable means null (unreadable is logged).
  - A/B: `SweepSpec.recall_ks` (new, default empty) adds `recall@k`; 40 rerank candidates (of 66 chunks), fixed before the first run.
- Follow-ups (found by the calibration, not fixed here):
  - The short-document modifier (F-SUG-04) uses the word total of the whole corpus; the code group (471 words) gets `code_aware` 200/0, which ranks 63/73. Check whether the threshold should apply per document, and whether 200 characters is usable for code.
  - `paragraph`, `code_aware` and the recommended sizes are not in the sweep grid; a later grid should include what the recommender emits.
  - Rerankers score `chunk.text` without the contextual prefix (embedding and BM25 retrieval include it). Consider passing `embed_text` to rerankers.
  - The best cells mostly use the `llm_pointwise` offline stub or keyword retrieval; re-run with real models (L4) before changing any rule on this evidence.

## P22b — Real-embedder calibration and the short-document modifier — DONE
- Features: X-BEN-04, X-BEN-05, F-SUG-04 (also F-EMB-06, F-REC-06).
- Acceptance: `retrivex bench calibrate` for the hash and, with `--embedder BAAI/bge-small-en-v1.5`, for bge, before and after the rule change; `retrivex bench ab --embedder BAAI/bge-small-en-v1.5`; `make check` (1187 backend unit tests, 2 frontend) and `make test-int` (283 tests) exit 0 in the normal `backend/.venv` (`logs/p22b_check.log`, `logs/p22b_int.log`). Before the rule change the new code reproduced the committed P22 hash results exactly (run into a scratch directory).
- Result, headline grid (48 cells per group), recommendation run exactly as recommended; mean regret in MRR@10, best and top-3 out of 4 groups:

  | embedder | rules | recommender | random cell | fixed default |
  |---|---|---|---|---|
  | bge | original | 0.161 (0, 0) | 0.104 (0.12, 0.31) | 0.044 (0, 1) |
  | bge | corrected | 0.115 (0, 0) | 0.104 (0.12, 0.31) | 0.044 (0, 1) |
  | hash | original | 0.129 (0, 0) | 0.134 (0.12, 0.29) | 0.162 (0, 0) |
  | hash | corrected | 0.095 (0, 0) | 0.134 (0.12, 0.29) | 0.162 (0, 0) |

  With the real embedder the recommender beats neither a random cell nor the fixed default. The random-cell gap after the correction (0.011) is barely outside the 0.01 "no different" margin.

Decisions, all made before the first run with `BAAI/bge-small-en-v1.5`:

1. **Headline grid excludes LLM-reranker cells** (`llm_pointwise`; the LLM is a fake stub, so such a cell is not a real result). They are left out of "best", the random-cell baseline, the fixed default and the recommender's rank, for the hash run and the bge run alike. The full grid stays as a secondary table.
2. **BGE query instruction.** The model card (snapshot `5c38ec7c405ec4b44b94cc5a9bb96e735b38267a`) suggests `Represent this sentence for searching relevant passages: ` on short queries that search passages, and none on passages. `LocalEmbedder.embed_query` sends the query as it is, so the instruction is added there. This follows the card, not a score; it is not tried both ways.
3. **Cross-encoders are unavailable inside calibration.** No cross-encoder is downloaded, and the recommendation must not depend on whether the `local` extra happens to be installed. So the reranker stays `flashrank` (BM25), as in P22.
4. **Short-document modifier (F-SUG-04).** Its purpose is to give finer chunks when there is very little text.
   - A `code_aware` choice is exempt from the size reduction. It is already protected from a method change because splitting definitions is harmful; the code chunker line-splits any definition longer than the chunk size, so shrinking does the same harm.
   - The input stays the corpus word total. The shrink addresses having only a handful of chunks to choose from, and what retrieval chooses among is everything indexed together. A short file in a larger corpus already has its own boundary, and cutting it finer only removes context. A total under 500 words also implies every file is under 500, so both readings of "short" agree whenever it fires. This is our reading: the spec states no rationale.
5. **Results are never overwritten.** `calibration/` and `contextual_ab/` (P22, hash) stay as they are; new runs go to new folders.
6. **Verdict wording:** a mean regret within 0.01 MRR@10 of another is "no different". Four groups, no significance test.

Implementation notes and deviations:
- Separate environment `backend/.venv-local` (gitignored): `UV_PROJECT_ENVIRONMENT=.venv-local uv sync --extra local --locked` with `--no-install-package` for `torch`, `triton`, the `cuda-*` and `nvidia-*` packages, then `uv pip install --python .venv-local/bin/python torch==2.16.0 --index-url https://download.pytorch.org/whl/cpu`. No lockfile change; run it with `uv run --no-sync`. Only `BAAI/bge-small-en-v1.5` was downloaded; runs used `HF_HUB_OFFLINE=1`.
- `bench calibrate` / `bench ab` take `--embedder` (hash or local model only). Without `--out` the directory is named after the embedder and, for calibration, the rules revision (`modifiers.RULES_REVISION`, now 2): `calibration_bge/`, `calibration_v2/`, `calibration_bge_v2/`, `contextual_ab_bge/`. The report is built from every such directory.
- `measured` in the recommend API now reads the current-revision directory of the recommended embedder and ranks over the headline grid (P22 ranked over all 72 cells). With the `local` extra the product recommends a cross-encoder, which was not calibrated, so `measured` is null there except where the reranker is still `flashrank` (for example priority `speed`).
- The short-text warning and note now say "under 500 words in total" (wording only).
- Contextual A/B with bge: every arm misses fewer than 5 of 75 questions, so it cannot discriminate. On hybrid without reranker MRR@10 falls from 0.876 to 0.797 with the context prefix.
- Bugs found and fixed: queries were embedded without the BGE instruction; a calibration run with the `local` extra installed would have recommended, and downloaded, a cross-encoder, so its result depended on the environment.
- Follow-ups (not changed here):
  - Likely main cause of the loss with bge, read from the stored cells: the recommender falls back to `flashrank` (BM25), and a BM25 rerank lowers MRR@10 by 0.044 on average with bge (worse in 68 of 96 cell pairs), while it raises it by 0.055 with the hash. The reranker rule ignores the embedder. Review it on held-out data, and calibrate the cross-encoder it recommends when the extra is installed.
  - The short-text shrink still has no measured support for any method.
  - `multi_query` and `sub_query` rewrites are embedded through `embed_documents`, so they get no query instruction. `evaluation/metrics.py` answer relevance now embeds the question with it.
  - A second corpus is needed before any rule change can be judged out of sample.

## R1 — Review section A: keyword search and benchmark validity — DONE
- Features: F-RET-02, F-RET-03, F-RET-04, F-RRK-06, F-RRK-07, F-RRK-08, F-EVL-09, F-EVL-10, X-BEN-03, X-BEN-04.
- Acceptance: `make check` and `make test-int` exit 0 in the normal `backend/.venv` (`logs/r1_check.log`, `logs/r1_int.log`). Every new fix test in `tests/unit/test_benchmark_validity.py` fails on 8206876 (the two cases that pass there, `3 1 2` and `**No**`, are controls); the parity and any-term integration tests describe behaviour the old query did not have (keyword MRR@10 0.260). Default sweep, calibration (hash, bge), contextual A/B (hash, bge) and backend parity regenerated at d13ea02. No new dependency, no migration, no model download.
- Keyword and hybrid search, Postgres against in-memory (75 answerable questions, 66 chunks of recursive 512/50, top 10, alpha 0.7; MRR@10 / recall@10):

  | search | in memory | Postgres before | Postgres after |
  |---|---|---|---|
  | keyword | 0.784 / 0.973 | 0.260 / 0.267 (52 questions with no result) | 0.753 / 0.987 |
  | hybrid, hash | 0.671 / 0.873 | 0.615 / 0.780 | 0.646 / 0.853 |
  | hybrid, bge | 0.869 / 0.987 | 0.842 / 0.980 | 0.845 / 0.987 |

- Calibration, headline grid (48 cells per group), mean regret; best and top-3 are 0/4 for the recommender in every row (random cell: best 0.12/4, top-3 0.29-0.31/4):

  | embedder | metric | exactly as recommended | nearest cell | random cell | fixed default |
  |---|---|---|---|---|---|
  | bge | MRR@10 | 0.115 | 0.128 | 0.104 | 0.044 |
  | hash | MRR@10 | 0.095 | 0.108 | 0.134 | 0.162 |
  | bge | MRR@2000c | 0.112 | 0.126 | 0.108 | 0.043 |
  | hash | MRR@2000c | 0.097 | 0.110 | 0.148 | 0.173 |

  With bge the recommender still does worse than a random cell and than the fixed default at MRR@10 (within 2,000 characters it is no better than random, 0.112 against 0.108, and still worse than the default). The MRR@10 figures equal the P22b ones to three decimals: the recommended cells (hybrid, BM25 rerank, plain chunks, in memory) are touched by none of the fixes.
- Why it loses with bge: the reranker. BM25 rerank lowers MRR@10 for every retriever (semantic 0.857 -> 0.811, keyword 0.840 -> 0.794, hybrid 0.884 -> 0.811, MMR 0.831 -> 0.812). The nearest cell without its reranker has mean regret 0.045 against 0.128, level with the fixed default. Alpha is not the cause: without a reranker hybrid 0.7 (0.884) beats semantic (0.857) and keyword (0.840). With the hash the same rerank helps semantic (+0.10) and MMR (+0.13), so the recommender's win there does not carry to a real embedder. Now in the report (`bench.report._why_section`). A diagnostic from in-sample cells; no rule was changed.
- MMR: in the whole-corpus sweep all 12 reranked MMR cells changed. In the calibration groups only one cell per embedder did: 22 of 24 group indexes have at most 20 chunks, so MMR still hands the reranker every chunk. The report says so per group.

Decisions:
1. **Postgres matches any term, and the query is plain text.** The lexemes of `to_tsvector('english', :q)` are OR-ed (bound parameter). Quotes, `-` and `or` are no longer operators, as in the in-memory BM25: a user can no longer force a phrase or exclude a word.
2. **No second ranking change.** OR with the existing `ts_rank_cd` left a gap of 0.031 (keyword) and 0.025 (hybrid), under the 0.1 line, so IDF weighting was not added.
3. **MMR candidates** are `max(fetch_k, 2 x returned)` in the sweep; cells without a reranker are unchanged (10 of 20).
4. **Equal character budget**: the first 2,000 retrieved characters; the chunk crossing the limit is cut there. Rankings stay 10 deep, so a few queries (`quality.budget_short_queries`) read less.
5. **Unanswerable top-1** is the raw score (reranker score, else cosine, else keyword score) with its scale in `score_scale`; null for rank-only scores (RRF, positional rerankers). Product evaluations record the same.
6. **nDCG ideal** for `parent_document` / `sentence_window` cells is the number of relevant non-overlapping windows; anywhere, it is never below the hits ranked.
7. **One set of results**: `calibration/` and `calibration_bge/` (pre-modifier rules) are removed (git history keeps them). `calibration_v2/` and `calibration_bge_v2/` keep their names, which carry the rules revision the recommend API reads. This supersedes P22b decision 5.
8. **Parity is committed data** (`bench/results/parity{,_bge}/`, written by `retrivex bench parity` inside a rolled-back transaction). An integration test bounds the gap at 0.1 and checks the committed hash figures within 0.02. The "before" figures in the report are constants in `bench/report.py`.

Existing tests changed:
- `tests/integration/test_retrieval_pg.py::test_keyword_search_is_and_semantics_on_the_postgres_backend` asserted the bug (a two-document query returns nothing). Replaced by `test_keyword_search_matches_any_term_on_the_postgres_backend`. No other existing test was touched.

Follow-ups (not changed here):
- The recommender's reranker rule ignores the embedder. Review it on held-out data and calibrate the cross-encoder the product recommends with the `local` extra.
- Product evaluation still takes the nDCG ideal from base chunks for window strategies (no longer 0 on a hit, but a perfect ranking can score below 1).
- In the product, MMR equals semantic when `top_k >= fetch_k`, including as an ensemble child.
- `ts_rank_cd` has no IDF; the 0.03 gap is for 66 chunks and may differ on a large corpus. An OR query also matches, and ranks, more rows than the old AND query.
- The HyDE keyword leg still uses the user's query only.
- Review sections B (uploads and jobs) and C (authentication) are open.

## R2 — Review section B: uploads and jobs — DONE
- Features: F-DOC-01, F-DOC-02, F-DOC-04, F-DOC-08, F-ANL-05, F-EVL-09, X-JOB-01.
- Acceptance: `make check` (1246 backend unit tests, 2 frontend) and `make test-int` (325 passed, none skipped) exit 0 (`logs/r2_check.log`, `logs/r2_int.log`). The new integration behaviour tests fail on b8cb653; the two that pass there (a bzip2 entry, stopping the worker) are controls. No migration, no new dependency.
- What happens now:
  1. A pure ASGI middleware (`body_limit.py`) refuses an upload without a session before reading its body, and caps every body by counting the bytes received (413 `request_too_large`). Against uvicorn a 130 MB upload without a token gets 401 with 0 bytes sent.
  2. Each file is extracted by `ingest/child.py`, a fresh exec'd interpreter with time, memory and output caps; a cap fails that document (no retry) or that `/analyze` entry (`extraction_limit`). Cancelling the job or losing its lease kills the child. `/analyze` returns its DB connection before extracting.
  3. A document is not left `processing`: cancel, exhausted attempts, a dead worker and a failed final save all end in `failed`; NUL and lone surrogates are sanitised; reprocess is refused only while a job for the document is queued or running.
  4. Every claim has its own lease token in `jobs.locked_by`; document writes lock the job row first; a lost lease aborts the handler.
  5. One ZIP-byte, text and extraction-time budget per `/analyze` request.
  6. Damaged LZMA, deflate or bzip2 entries and deeply nested JSON fail alone.
- New settings (defaults): `max_json_body_mb` 8, `extraction_timeout_seconds` 120, `extraction_max_memory_mb` 1024, `extraction_max_output_mb` 20, `extraction_max_concurrency` 4, `extraction_request_timeout_seconds` 300, `analyze_max_text_mb` 100. Upload body caps are derived: one file `max_upload_size_mb` + 1 MB; batch and corpus `max(max_upload_size_mb, zip_max_total_mb)` + 1 MB; dataset import 10 + 1 MB.
- Overhead per file (median of 9, fixtures, this machine): txt/md/code 0.1 ms in process to about 63 ms in a child; DOCX 18 to 143 ms; PDF 21 to 170 ms.

Decisions:
1. **Exec per file, no pool and no fork.** 60-150 ms is small beside the job queue, and a fresh process has nothing to leak between files. The child gets no settings or secrets in its environment.
2. **Memory cap is `RLIMIT_AS` above the loaded interpreter.** Linux only; elsewhere no cap is set and a warning is logged.
3. **Behaviour changes**: a batch or corpus request is now capped in total (it was unbounded across files); JSON bodies over 8 MB are refused, although the evaluate schemas allow more in theory; a file with more than 20 MB of text now fails, including a plain text file the 100 MB upload limit accepts; reprocessing a `pending` document whose job has not run is 409 (it queued a second job).
4. **Lease token in the existing `locked_by` column**, so no migration; 0008 and 0009 stay reserved for P24 and P26. `queue.claim` takes the token from its caller.
5. **Abandoned jobs settle their row** (`queue.on_abandoned`): documents, and also evaluation and benchmark runs, which the new abort on a lost lease could otherwise leave `running`.
6. **Also fixed**: a deeply nested dataset import line returned 500; a database error no longer copies its parameters (which can hold document text) into `jobs.error`.

Existing tests changed: none. Tests were only added (`test_documents.py`, `test_evaluation_runs.py` and new files).

Follow-ups (not changed here):
- Analysis and chunking of already extracted text have no time limit.
- No per-user limit on concurrent or total uploads, and no request body read timeout.
- A hostile corpus can occupy extraction slots, delaying other requests and jobs by up to one timeout per queued file.
- A `dataset.synthesize`, chunking or AI-analysis job that is abandoned has no settle hook (none of them was found to leave a status behind).
- A legitimate very large PDF can now hit the 120 s or 1024 MB caps; raise the settings if so.
- Review section C (authentication) is open.

## R3 — Review section C: authentication, model spending, private values — DONE
- Features: X-AUTH-01, X-RL-01, F-EVL-07, F-EVL-09, F-RRK-03.
- Acceptance: `make check` (1272 backend unit tests, 2 frontend) and `make test-int` (335 passed, none skipped) exit 0 (`logs/r3_check.log`, `logs/r3_int.log`). Tests use an injected clock for the throttle and the daily cap; the duplicate-registration race and the cap (including concurrent charges and a restart) run on real Postgres. The window nDCG test was seen failing on the old code; the other new tests exercise behaviour or modules that did not exist at 988ade3. No migration, no new dependency. One existing test changed: `test_ai_analyze_completes_with_the_fallback_when_the_model_replies_badly` now lists its model `m` in `allowed_llm_models` (it named a model the server did not configure, which is now refused); its assertions are unchanged.
- What happens now:
  1. Login and register are throttled before any hashing (429 `RATE_LIMIT_EXCEEDED` with `Retry-After`); Argon2 runs in its own threads and no pooled connection is held meanwhile.
  2. The minute limit counts the estimated paid model calls of a request; one that can never fit is 400 `request_too_large_for_limit`. A per-user daily cap is charged before every paid request, in requests and jobs alike. Only configured LLM and hosted embedding models can be named (422 `model_not_allowed`).
  3. `hide_parameters=True`; log records, `jobs.error` and evaluation errors that involve a database error keep types, SQLSTATE and stack frames, never messages. Simultaneous duplicate registration is 409.
  4. Cross-encoders are limited to the three known models.
  5. Production refuses a secret containing `change-me` (or shorter than 16) and `*` as a CORS origin; open registration with a paid provider logs a warning at startup.
  6. Evaluations score parent and sentence-window nDCG with the sweep's ideal (`bench.sweep.relevant_result_counts`).
- New settings (defaults): `daily_model_call_cap` 2000, `login_rate_limit_per_ip` 20/min, `login_rate_limit_per_email` 10/min, `register_rate_limit_per_ip_per_hour` 10, `password_hash_concurrency` 2, `trusted_proxy` false, `allowed_llm_models` and `allowed_embedding_models` empty. `rate_limit_per_minute` stays 100.

Decisions:
1. **Email throttle: 10 attempts in a 60 s window.** A stranger can block an owner's login only while still sending, and for under a minute after. Limiters keep at most 10,000 keys each, least recently used dropped first; IPv6 clients are grouped by /64.
2. **`X-Forwarded-For` is read only with `RETRIVEX_TRUSTED_PROXY=true`** (last entry). uvicorn itself trusts it from 127.0.0.1 unless started with `--no-proxy-headers`; `make dev-api` now passes that, and a deployment should too.
3. **Offline providers (fake, hash, local) are free**: they cost one request against the minute, as before, and nothing against the day.
4. **The daily count lives in `jobs`** (one finished `usage.model_calls` row per user and UTC day, fixed id, atomic upsert), so there is no migration and 0008/0009 stay reserved. The job list hides these rows.
5. **The daily cap is exact, the estimates are not.** Every paid request is charged as it is made. Estimates only refuse work early and weigh the minute limit; claim metrics assume about one claim per sentence.
6. **Background jobs are not weighted against the minute limit** (a normal evaluation would never fit); they are bounded by the daily cap and the two worker loops.
7. **A configured LLM means `llm_model` plus `allowed_llm_models`.** A local OpenAI-compatible server (Ollama, vLLM) counts as paid.
8. **Registration still says when an email is taken** (review C.4). Accepted: there is no email service to answer out of band; the throttle limits probing.

Behaviour changes: with a real provider, a full 50-item evaluation batch is over 100 estimated calls and is refused (split it or raise the limit); hosted embedding models other than the default must be listed, although the catalogue still shows them as available; other cross-encoder names are 400.

Follow-ups (not changed here):
- The cap is per account: with registration open, more accounts mean more spend (10 per hour per address). Turn registration off for a public demo.
- Throttle and minute limit are per API process. A distributed flood can still queue hash requests.
- Logout does not revoke a copied Bearer token (P02 decision).

## P23 — Strategy guide — DONE
- Features: F-GDE-01, F-GDE-02, F-GDE-03, F-GDE-04, F-UI-26 (backend half). A public, read-only catalogue of 39 strategies (8 chunking, 18 retrieval, 13 reranking) with search and filters, pairs, comparison of 2 or 3 entries and a decision tree per category.
- Acceptance: `make check` (1298 backend unit tests, 2 frontend) and `make test-int` (343 passed, none skipped, `test_guide_api.py` included) exit 0 (`logs/p23_check.log`, `logs/p23_int.log`).

Deviations and decisions:
1. **10 supplementary entries**, so every vocabulary id resolves. They answer by id only: not listed, searched or counted. BUILD_PLAN asks both for 8/18/13 and for an entry per technique id.
2. **Availability comes from the live vocabulary**, not from the JSON, because it depends on keys and installed extras.
3. **14 entries are `requires_llm`**, not the spec's 12: `query_expansion` and `cascade` call the model in this build.
4. **Field names are `use_when`, `avoid_when` and `pairs_with`.**
5. **The benchmark overrides the spec's advice.** A lexical rerank (`bm25`, `flashrank`) is not advised after a neural embedder, retrieval entries do not pair with it, tiers were adjusted (`keyword`, semantic chunking, `flashrank`), and contextual recall gains are attributed to the published results.
6. **Ids are unique per category only**; `?category=` picks between them and spec names are aliases.

Follow-ups:
- `decision_trees.json` is tied to the recommender rules by `test_every_tree_leaf_is_reachable_by_the_engine`: a rule change that stops naming a leaf or changes a default updates the trees in the same change (R4).
- The `cascade` default stages and its example config still start with a lexical rerank; not measured as a pre-filter before a cross-encoder.

## M1 — The benchmark measures what it says — DONE

### M1a: guards and failure accounting
- Features: F-EVL-10, X-BEN-03, X-BEN-04, X-BEN-05 (review A5-1, A5-2, A5-4, A6-1 to A6-6). No published metric changes; nothing under `bench/results/` or `docs/benchmark-report.md` was touched.
- Verdicts: all confirmed. None had altered a published number: all 80 golden items are used, no published cell had a failed query where the count was stored, and no quote repeats.
- What changed: unknown documents, wrong groups, groups without a question and repeated quotes are errors; a cell with a failed query is `failed` and has no metrics; every mean is over the same complete groups, the others listed with their reason; failed cells are listed; results carry corpus and golden hashes, `in_sample` and `measurement_revision`; other inputs need `--out`, are refused beside results they do not match, and get no in-sample text.
- Acceptance: `make check` (1329 backend unit tests, 2 frontend) and `make test-int` (343 passed) exit 0.
- Control (hash, into `logs/m1a-control/`, not committed): `calibrate`, `run` and `ab` against the committed files: 376 cells and 8,635 numbers compared, largest difference 0.0; mean regrets 0.095 (exact), 0.108 (nearest), 0.162 (fixed default) and 0.134 (random) as published. Rendering the report from the committed results adds one line, the corpus and golden file names.
- Existing tests changed: none. New: `tests/unit/test_bench_guards.py`.

Deviations and decisions:
1. `check_groups` has a `require_answerable` flag: `run` and `ab` skip the empty-group rule.
2. The CLI adds the new `environment` keys after the run, so calibration's key whitelist is unchanged. `cells` gained `quality`, the headline view `ran` per group.
3. Without `--report`, an output directory outside the report's globs writes no report, so `heldout_*` under `bench/results/` leaves the published one alone.
4. `run_calibration` also resolves the whole golden set before the first sweep, so a bad document name or quote fails there too.
5. The rerank diagnostic and the per-group chunk-size table also use only complete groups; the whole-corpus row also needs that group's whole-corpus grid to be complete.

Follow-ups:
- In the product, a benchmark over a dataset that names a document the project no longer has ready, or whose quote occurs twice, is now 400 `dataset_does_not_fit`. The dataset API does not report repeated quotes, so the first sign is at benchmark time.
- The report still says the corpus and questions were written by coding agents for this project, whatever the corpus. HOLDOUT should check that line.

### M1b: one candidate-pool rule, the top-1 figure, regenerated results
- Features: F-RET-03, F-EVL-09, F-EVL-10, X-BEN-03, X-BEN-04, X-BEN-05 (review A5-3 = B1-2, A5-5). Measurement revision 2.
- Verdicts: both confirmed. A5-3: hybrid's first 5 at `top_k` 5 and 10 differed in 29 of 75 questions, 19 as sets (hash, recursive 512/50).
- The rule (D18 amendment): each leg of semantic, keyword, hybrid and metadata_filter fetches `max(40, fetch_k, 2 * top_k)`; a sweep gives every cell one breadth, `max(spec.fetch_k, 40, 2 * max(depth, candidates))`. Reason: the hybrid score is a min-max over the pool, so the pool must not depend on the number of results asked for. It was **not** chosen by score: with the hash it makes the published fixed-default regret worse (0.162 to 0.167; 0.1625 to 0.1675).
- 5b: `unans. top-1` reads the first result's leg score, not the best in the list; no figure when the first result has none. Only that column uses it.
- Acceptance: `make check` (1434 backend unit tests, 2 frontend) and `make test-int` (352 passed) exit 0. The report rendered from the published results equals the staging one.
- Regeneration (at 6edf82a): 0 failed or degraded queries, 0 failed cells, 0 incomplete groups. 25 cells moved, all hybrid or MMR without a reranker, all as expected: `default` 12, `calibration_v2` 4 (`technical`, recursive-512 and heading_based-1024; recursive-512 MMR only in nDCG@10), `calibration_bge_v2` 1 (heading_based-1024 hybrid, `technical`, .960 to .980), `contextual_ab` 2, `contextual_ab_bge` 2 (the contextual arm, not predicted: .797 to .819), `parity` and `parity_bge` 2 each (hybrid). In `default`, hybrid recall and hit@10 move both ways (recursive 512/50 hit@10 .880 to .853).
- Also moved, outside the plan's table, because calibration's whole-corpus grid has large indexes too: bge whole-corpus mean regret .154 to .159, hash full-grid default .183 to .188. Control: with the old pool rule emulated in memory, the new code reproduces both published calibration files with no value differing by more than 1e-9, so the rule is the only cause.

| mean regret in MRR@10, before → after | hash | bge |
|---|---|---|
| recommender, exactly as recommended | .095 → .095 | .115 → .115 |
| recommender, nearest cell | .108 → .108 | .128 → .128 |
| random cell | .134 → .134 | .104 → .104 |
| fixed default | .162 → .167 | .044 → .044 |
| fixed default, within 2,000 characters | .173 → .178 | .043 → .043 |

| hybrid without a reranker, MRR@10, before → after | hash | bge |
|---|---|---|
| per-group indexes | .788 → .789 | .884 → .885 |
| whole corpus, mean of 6 chunkers | .654 → .673 | not run |
| A/B, plain | .670 → .703 | .876 → .868 |
| A/B, contextual | .698 → .729 | .797 → .819 |

`unans. top-1` before → after (the pool rule and 5b together; only hybrid cells moved):

| cell (hybrid, no reranker) | before | after |
|---|---|---|
| default, fixed-512/50 | .270 | .265 |
| default, recursive-512/50 | .287 | .283 |
| default, recursive-1024/100 | .272 | .267 |
| default, sentence-512 | .282 | .271 |
| default, heading_based-1024 | .325 | .299 |
| default, semantic-512 | .286 | .281 |
| contextual_ab, plain | .287 | .271 |
| contextual_ab, contextual | .341 | .326 |
| contextual_ab_bge, plain | .733 | .727 |
| contextual_ab_bge, contextual | .719 | .710 |

Tests changed: `test_retrieval_memory.py` (`test_hybrid_worked_example_alpha_07`, `test_alpha_extremes...`: the legs now fetch 40) and `retrieval_contract.py` (hybrid weighted sum: pool 40). Two in `test_bench_guards.py` assumed revision 1: the "another revision" one now uses current + 1, and the "results without hashes" one makes its copies and the code revision 1 itself. New in `test_benchmark_validity.py`: ranking prefix, top 5 independent of `top_k`, `candidate_pool`, sweep breadth, refused `fetch_k`, first-result top-1.

Left alone:
- `sentence_window`, `parent_document` and the augmented strategies still search `2 * top_k` (none is in a published grid).
- MMR in the product keeps `fetch_k` 20, so the sweep's MMR cells (40) choose from more; the report says so. `ensemble` is unchanged.
- Recommendations already stored keep the old `measured` ranks. A queued benchmark whose sweep has a retriever `fetch_k` below the breadth now fails validation.

Follow-ups:
- R4 must re-read its evidence against revision 2, and P23's quoted figures should be checked (M1 plan, section 8).

## Fix — analysis regexes
- One uploaded document could freeze the API: the code patterns in `analysis/classify.py` and `analysis/signals.py` backtracked super-linearly (stalls of many seconds on 3,000 spaces, 20,000 newlines or 40,000 curly quotes). Indentation under `MULTILINE` is now `^[^\S\n]*+`, adjacent runs no longer overlap, and the dialogue pattern tries only the first opening curly quote of a quotation.
- Results are unchanged: old and new patterns agree on the repository's samples, sources and tests and on 1,000,000 random strings (17.4 million comparisons, 0 differences).
- At 50,000 characters of adversarial input the worst `compute_signals` call is about 0.5 s and the worst `classify` call about 0.9 s, on a loaded machine. `tests/unit/test_analysis_regexes.py` guards this.

## Fix — uploads (review B2)
- Fixed all six findings, each with a test that failed on `c25f67b`: unbounded bzip2/LZMA reads (HIGH; the reviewer's 755-byte archive grew the API process by 1,597 MB, now 0 MB), unbounded ZIP entry count and skipped list, 500 on bad ZIP headers, pre-body authentication skipped by a trailing `%0A`, damaged DOCX retried as a server fault, externally killed extraction never retried.
- Acceptance: `make check` (1337 backend unit tests, 2 frontend) and `make test-int` (352 passed, own database `retrivex_test_uploads`, `db-up` skipped) exit 0. A fresh worktree needs `pnpm exec next typegen` before the frontend typecheck.

Behaviour changes (no response field added; OpenAPI unchanged):
1. **Only stored and deflated ZIP entries are read.** Others are skipped as `unsupported_compression`. `test_a_damaged_zip_entry_fails_alone` now covers deflate and stored instead of deflate, bzip2 and LZMA; bzip2 and LZMA have their own skip tests.
2. **An upload holding more than 10 x `zip_max_entries` entries is 400 `too_many_entries`**, counted before `zipfile` parses the directory and shared by all archives of an analysis request. Folders and ignored files (`node_modules`) count. A directory over 512 bytes per permitted entry is refused the same way.
3. **At most 1,000 skipped entries are named per request**; each archive with more gets one `more_skipped` item with the count.
4. A child ended by SIGTERM, SIGINT or SIGKILL is retried up to `max_attempts`; the message names both possible causes.

## R4: reasoning, written before the change

No recommender rule has changed yet. With `BAAI/bge-small-en-v1.5` the recommender's mean regret in MRR@10 is 0.115, against 0.104 for a random grid cell and 0.044 for the fixed default (recursive 512/50, hybrid, no reranker). With the hash it is 0.095, against 0.134 and 0.167: there the recommender already beats the default. R4 starts from the default and leaves it only where the in-sample evidence supports that.

Evidence: `bench/results/r4_evidence.json`, written by `scripts/r4_evidence.py` (measurement revision 2), and the committed `calibration*_v2` runs. All rows hybrid (a=0.7), MRR@10 per group. **Bold**: the chunker today's rules pick there.

| `bge-small-en-v1.5` | code (15) | policy (19) | support (16) | technical (25) |
|---|---|---|---|---|
| recursive 512/50, no reranker (default) | .682 | .961 | .882 | .980 |
| the same, BM25 rerank | .639 | .860 | .773 | .870 |
| the same, cross-encoder `bge-reranker-base` | .883 | .947 | .891 | .948 |
| code_aware 400/0 | **.750** | .930 | .797 | .847 |
| paragraph 400/50 | .761 | .947 | **.812** | .960 |
| heading_based 512/50 | .682 | **.934** | .839 | .980 |
| heading_based 600/75 | .686 | .974 | .841 | **.980** |
| heading_based 700/100 | .752 | .974 | .841 | .980 |
| recursive 1024/100 | .672 | 1.000 | .927 | 1.000 |

| hash, BM25 rerank (what its rules use) | code | policy | support | technical |
|---|---|---|---|---|
| recursive 512/50 | .639 | .860 | .773 | .870 |
| code_aware 400/0 | **.663** | .763 | .815 | .808 |
| paragraph 400/50 | .634 | .850 | **.818** | .865 |
| heading_based 512/50 | .639 | **.851** | .799 | .893 |
| heading_based 600/75 | .578 | .868 | .812 | **.893** |
| heading_based 700/100 | .600 | .860 | .818 | .893 |
| recursive 1024/100 | .639 | .921 | .938 | .893 |

Rules that fire on the four groups: `code_heavy` (code), the complex-structure modifier (policy), `support_qa` (support), `headings` (technical); retrieval is `default_hybrid` and reranking `priority_accuracy` in all four. `hierarchical_headings`, `questions`, `long_sentences`, `short_text`, `tables`, `small_diverse` (highest vocabulary diversity .567, threshold .7) and the repetition modifier never fire.

Decisions, and how well the evidence carries each:

| decision | evidence | verdict |
|---|---|---|
| Real embedder: no BM25 / flashrank rerank | hybrid .885 to .811 (per-group indexes, weighted by questions); worse in 19 of 24 cell pairs; at the default worse in all 4 groups (-.043, -.100, -.109, -.110) | **Supported**, the best-supported change |
| Hash: keep today's reranking rules | hybrid .789 to .809 (better in 17 of 24), semantic +.102; better in all 4 groups at the default | **Supported** |
| Real embedder: cross-encoder is the first alternative, not the pick | +.202, -.013, +.009, -.032: a gain in one group; median .7 to 1.7 s a query (20 candidates, 4 CPU threads, one run) | **Supported**, with a caveat below. One model tested |
| LLM rerankers and cascade: alternative only | only a stub LLM was ever run; a cascade starts with BM25 | **Untested**, nothing measured |
| Drop the complex-structure modifier | -.026 on policy (hash -.009) | **Weakly supported**: .026 is one question of 19 moving from rank 1 to 2 |
| Drop `headings` | technical .000 with bge (it was -.020 at the old candidate pool); hash **+.023** | **Weakened**: no harm shown, only no gain with bge; the hash favours the rule |
| Drop `hierarchical_headings` | never fires; its 700/100 size scores .000 and +.013 on the two heading-rich groups (technical, policy) | **Not tested** as a rule |
| Drop `support_qa` | -.069 with bge; hash **+.045** | **Supported for bge, contradicted by the hash** |
| Keep `code_heavy` | +.068 bge, +.024 hash | **Supported, weakly**: one group of 15 questions, and paragraph 400/50 does as well with bge (.761) |
| Never-fired rules are not picked | with bge the nearest grid cells are no better than the default (mean regret: sentence-512 .091, semantic-512 .047, default .044). With the hash and no reranker both beat it (.143, .118, .167); with BM25, semantic-512 is .111 and sentence-512 .136 against .115 | **Weak**: absence of support for bge, not evidence against. The rules' own sizes and overlaps were not measured |
| Drop `small_diverse`: always hybrid with content signals | hybrid beats semantic in 17 of 24 pairs with bge (4 worse, 3 equal), 24 of 24 with the hash | **Supported** in general; the rule's own trigger never occurs here |
| Do not adopt 1024/100 | mean regret .020 against .044 (within 2,000 characters .019 against .043) | **Stands**: best of 48 cells on 4 groups, and with 6 to 10 chunks per index the top 10 is nearly everything |
| Do not adopt keyword-only for the hash | keyword beats hybrid in 22 of 24 pairs | **A judgement** against the evidence: the hash is a stand-in |

So the rules become: (1) recursive 512/50, or code_aware 400/0 above 30% code; (2) hybrid; (3) no reranker with a real embedder, today's rules with the hash.

`headings` is dropped on the principle above, not on evidence against it: a tie with bge is no support for leaving the default. Keeping it would leave bge's expected regret unchanged and lower the hash's from .109 to about .104. Texts that report a dropped rule must say it did not beat the default with bge, never that it hurt, and must not claim "no support" where the hash favours it (`headings`, `support_qa`).

Expected in-sample mean regret in MRR@10:

| | new rules | today's recommender | fixed default | random cell |
|---|---|---|---|---|
| bge, as the calibration headline counts it | .029 | .115 | .044 | .104 |
| bge, all against one best per group | .029 | | .046 | .106 |
| bge, within 2,000 characters (headline) | .031 | .112 | .043 | .108 |
| hash | .109 | .095 | .167 | .134 |
| hash, within 2,000 characters | .111 | .097 | .179 | .148 |

The headline counts a recommended cell that is outside the grid (code_aware 400/0) in the best for the recommender only, so it shows the default .002 closer than it is. The hash gets worse (.095 to .109); accepted, since the change is for real embedders.

What the evidence cannot support:
- **That the new rules beat the default.** With bge they are the default in 3 of 4 groups; the whole difference is the code group, seen before `code_heavy` was kept.
- **Anything out of sample.** The rules were chosen on the same numbers that will now flatter them. .029 is not an estimate of performance on another corpus.
- **Fine differences.** One question moving from rank 1 to 2 changes a group's MRR@10 by .020 to .033. Most chunker differences above are that small.
- Other embedders (one neural model was measured, though the reranking rule applies to all), other cross-encoders, long documents, large indexes, augmentations, stated-requirement rules.

Caveat on the cross-encoder: by the standard that keeps `code_heavy` (a gain in the code group) it has the stronger case there (+.202 against +.068), and its unweighted mean over the four groups is +.041. It is not the pick because of its cost per query and because one model was tested. That is a judgement, not a measurement; code_aware with a cross-encoder was not measured.

## R4a — Evidence, reasoning and catalogue fix — DONE

- Features: F-REC-01, F-REC-05, F-REC-06, F-REC-07, F-SUG-04, F-EMB-06, X-BEN-04. No recommender rule changed; no tag.
- Evidence and reasoning: the section above, committed before anything else.
- Catalogue: with a provider key set, every hosted embedding model was listed as available, although a request naming one that is neither the default nor in `RETRIVEX_ALLOWED_EMBEDDING_MODELS` is refused. The catalogue (so also the vocabulary and the recommender) and the allowlist now share `catalogue.is_listed`. `availability()` is unchanged: it still decides refusal and pricing.
- Acceptance: `make check` (1483 backend unit tests, 2 frontend) and `make test-int` (352 passed) exit 0.
- Reproducibility: a second hash run gave the same 56 cells and derived figures; the bge cells were run once, and 20 of them equal cells of `calibration_bge_v2` within 1e-9. `--derive-only` rewrites the committed file byte for byte.
- Existing tests changed: `test_catalogue_availability_follows_the_environment` and `test_a_key_makes_hosted_models_available` now enable the model, and assert that a key alone does not. New: `test_hosted_models_are_available_only_when_the_operator_enabled_them`, `test_catalogue_and_allowlist_agree`.

Deviations and decisions:
1. The R4 plan says seven chunker rows but names six chunkers; the seventh measured is heading_based 700/100, the size of `hierarchical_headings`.
2. The evidence file also holds the derived figures (pair counts, regrets), so that every quoted number can be traced to it.
3. Those derived figures were recomputed with `--derive-only` after the measuring run (pair means weighted by questions, as in the report; default and random added against the same best), so `git_sha` names the commit that measured.
4. The cross-encoder rows were run for both embedders.

Follow-ups for R4b:
- Decide `headings` and the wording of the chunking `skipped` note (see the reasoning): the hash favours `headings` and `support_qa`.
- The calibration headline counts an off-grid recommended cell in the best for the recommender only; the report's comparison with the default should say so.

## Fix — chunking (review A1)
- Findings 1-6 and 8 are fixed, each with a test that failed on `8c02fd0`. The same quadratic matching was in three `code_aware` definition patterns (not in the review; about 16 s at 200,000 characters, estimated from 0.25 s at 25,000); fixed too.
- `overlap` is at most half of `chunk_size`, and `window_overlap` at most half of the window, for every `ChunkConfig` and the cost estimator. The default window overlap is 0, so no exception was needed.
- Finding 6: a long sentence is still split on words first; lines are used before cutting inside a token. Starting at the line level, as suggested, moved `sentence 512/50` chunks of `retry_utils.py`.
- **Finding 7 is not fixed**: not counting trailing whitespace moves benchmark-corpus chunks (`heading_based 600/75` on `data_retention_policy.txt`; applied at every level also `semantic 512/50` on `retry_utils.py`). Decide before the next published run.
- Sample corpus: chunk spans and metadata of 9 documents under 11 configs are identical before and after (798 chunks).
- Acceptance: `make check` (1490 backend unit tests, 2 frontend) and the integration tests (353, on `retrivex_test_chunking*`) pass.

Behaviour changes:
1. A config over the new limit is 422. That includes `chunk_size` under 100 with the default overlap 50, window 3 with `window_overlap` 2, and a bad window that used to be 400.
2. A project whose stored config breaks a rule gets 422 naming it on the next run without a new config; the project stays readable. A job already queued with one fails with the same message.
3. Code files get no headings from their comments, only the `# File:` line. Stored chunks are not recomputed until a run with `force`.

Follow-ups: `bench` corpus loading does not pass `file_type` (no effect on the sample corpus); `semantic` still cuts space-free lines mid-token; YAML files are still scanned for `#` headings.

## Fix — datasets and evaluations (review A7)
- Fixed the two HIGH and five MEDIUM findings, each with a test that failed on `8c02fd0`. The five LOW ones are left for a later round.
- Limits (API only; CLI sweeps and stored datasets are not held to them): 200 sweep cells and 64 KiB of sweep JSON; one queued or running benchmark per user; 20 evidence quotes of 4,000 characters per item; a synthesis makes at most `2 * ceil(n / 2) + 4` model calls and stops after 3 passages in a row with nothing usable.
- Decisions: a filename shared by documents with different text is refused wherever evidence names it (identical copies count as one), and relevance is matched by document id. A benchmark keeps every document, as `name (copy 2).ext`. A rule analysis keeps `ai_selection`, now carrying the `corpus_fingerprint` it was made for.
- Control: the default hash sweep into `logs/control-a7` equals `bench/results/default/results.json` (72 cells, 5,868 values within 1e-9, latency excluded).

Behaviour changes (no response schema changed): 422 for an oversized sweep; 409 for a second benchmark; 400 `evidence_limit` and `ambiguous_document_name`; new keys in an evaluation's `summary` (`degraded_items`, `partial_rerank_items`, `unanswered_items`, `unjudged_items`, `metric_problem_items`, `metric_items`, `uneven_metrics`) and result `metrics` (`rerank_status`, `augmentation_status`); the synthesis usage check asks for the call bound.

Follow-ups:
- The UI does not show the new counts or a stale AI selection yet.
- `relevant_result_counts` still runs on the event loop (items x chunks x spans).

## R4 — Recommender rules that follow the evidence — DONE

- Features: F-REC-01, F-REC-03, F-REC-04, F-REC-05, F-REC-06, F-REC-07, F-REC-08, F-REC-09, F-SUG-04, X-BEN-04. R4a is above; this is R4b (R4 plan section 4, items 4 to 12).
- Rules (revision 3, D30): with content signals recursive 512/50, or `code_aware` 400/0 above 30% code, and hybrid; no reranker after a neural embedding model on both paths, today's rules after the hash. What the decision function or a modifier would have picked is listed as skipped (`not_supported`). The embedding stage runs first. `none` is a vocabulary choice, not a rerank method. No rule, threshold, grid or question was changed after a result.
- Results in `bench/results/calibration_v3` and `calibration_bge_v3` (at 41bec8c); `_v2` kept. All 72 cells of every group, so also the 48 of the headline, equal those of `_v2` for both embedders (largest difference 0.0). Mean regret in MRR@10, recommendation run exactly as recommended:

  | embedder | recommender before → after | random cell | fixed default |
  |---|---|---|---|
  | bge | 0.115 → 0.029 | 0.104 → 0.104 | 0.044 → 0.044 |
  | hash | 0.095 → 0.109 (**worse**) | 0.134 → 0.134 | 0.167 → 0.167 |

  | recommender's regret by group | code | policy | support | technical |
  |---|---|---|---|---|
  | bge | 0.077 → 0.000 | 0.149 → 0.040 | 0.120 → 0.056 | 0.112 → 0.020 |
  | hash | 0.076 → 0.076 | 0.097 → 0.087 | 0.120 → 0.165 | 0.087 → 0.110 |

  Against one best per group for every choice: bge recommender 0.029, default 0.046, random 0.106. All figures are within 0.001 of the expectation written before the change.
- **What this does not show:** that the recommender beats the default. With bge it is the default in 3 of 4 groups; the whole difference is the code group. The rules were chosen on these same numbers.
- Acceptance: `make check` and `make test-int` exit 0 (1587 backend unit tests, 2 frontend, 370 integration); `docs/benchmark-report.md` regenerates identically from the committed results (now a unit test).
- Existing tests changed (all in `test_recommend.py` unless named):
  - `test_chunking_primary`: the heading case expects recursive 512/50.
  - `test_confidence_grows_with_the_signal_margin`: the question case left the parametrization (replaced by `test_a_dropped_rule_leaves_the_default_confidence`); the test runs on the hash-only vocabulary, for the word-count case.
  - `test_retrieval_rules`: a small diverse corpus gets hybrid, with a note on `semantic`.
  - `test_modifiers_reach_the_chunking_stage`: the modifier's chunker is skipped, not picked, and warns no more.
  - `test_reranking_rules`, `test_requirements_path`, `test_cost_and_latency_estimates_are_numeric`: reranker assertions unchanged, on the hash-only vocabulary.
  - **Not in the plan's list:** `test_chunking_augmentations` (its synthetic signals have no words, so the short-text rule fires and, per item 5, is now listed as skipped; the test compares the other entries as before and asserts that one too); `test_summary_names_the_type_and_every_technique` (`none` reads "no reranker", item 6).
  - `test_guide.py`: `test_example_configs_are_accepted_by_the_real_schemas` skips `none`; `test_every_tree_leaf_is_reachable_by_the_engine` adds `real_embedder=True` inputs.
  - `test_calibrate.py`: revision 3 directory names added. The other listed changes (profile why-not text, report caveat, the two catalogue tests, done in R4a) needed no edit here.
  - Everything else is new tests.
- Deviations and decisions:
  1. The `skipped` text says the hash favoured a rule only for `headings` and `support_qa`: for the structure modifier it did not (-0.009).
  2. The why-not of `cross_encoder` also says that its own model (ms-marco-MiniLM) was not measured: the figures are from `bge-reranker-base`.
  3. LLM selector: `none` is only ever a primary; it is dropped beside another reranker and never added to reach a minimum count.
  4. Report: with revision 3 results measured in-sample the verdict states what was picked and no win; the reranker diagnostic reads the revision 2 runs (any runs where there are none); the second-review table stays on revision 2; chunk-size tables use one run per embedder.
  5. Guide: the reranking tree asks first whether a neural embedding model is in use; the `flashrank` leaf of the hash branch was shortened.
  6. Rebased onto main (the chunking and evaluation fixes) before calibrating.
- Follow-ups:
  - The LLM selector leaves out word-based rerankers by the **first-ranked** embedder (plan item 8). With the hash as default, a local model that the rules or the LLM then pick (budget `free`, `local` extra) can still come with `bm25` from the LLM.
  - Alternatives for chunking and retrieval still offer `heading_based` and `semantic`, beside why-not entries that say they are not supported.
  - P28a: `choices.reranking` is null for `none`.

## HOLDOUT, fixed before the run

Written in step 0, before the set was opened. Section numbers are those of the plan (HOLDOUT). Where 1b and another section differ, 1b wins.

### 3. Definitions, fixed now (copied from the plan)

- **Unit: the manifest group.** Each group is analysed as one project, gets one recommendation, and counts once, whatever
  its number of questions. Unanswerable questions do not enter MRR.
- **Arms:** `r4` (rules at `review/R4`), `r3` (rules at `review/R3`), `default` (recursive 512/50, hybrid a=0.7, no
  reranker), `random` (mean over the 48 headline cells: the exact expectation, no sampling). `r4` and `r3` are run exactly
  as recommended, not as the nearest cell.
- **Primary metric:** MRR@10 per group. **Primary quantity:** paired difference `r4 - X`, averaged over groups, for X =
  random, default, r3. It does not depend on which cell is best.
- **Regret** (what the in-sample report uses): best MRR@10 in the group minus the arm's. Best is taken over the 48 cells plus
  the exact r4 and r3 cells, the same for every arm. The usual `headline` figures (best over the grid plus only the
  recommended cell) stay in `results.json`; say in the report that the two can differ slightly.
- **Secondary:** the same with `mrr@2000c`; top-1 and top-3 counts; groups won, tied, lost. Whole-corpus figures are listed,
  not interpreted.
- **Uncertainty:** (a) main: 10,000 bootstrap resamples of the groups, `random.Random(42)`, 2.5 and 97.5 percentiles of the
  mean difference; (b) 10,000 resamples of questions within each group, groups kept, for r4 against default and r3. (a) is
  about other collections, (b) about other questions on these ones. With fewer than 6 groups, (a) is printed with "too few
  groups for a reliable interval".
- **Verdict** from (a): `better` if the mean difference is above 0.01 and the interval is above 0; `worse` is the mirror
  image; `same` if every group's difference is 0; otherwise `not distinguished`. With fewer than 6 groups the words are "is
  higher/lower in these N groups" and never "better". 0.01 is the report's existing margin.
- The hash embedder is not run: it is a stand-in, and a second table invites choosing the nicer one.

### 1b. Amendments fixed by the orchestrator on 2026-12-24, before the set was opened (they win over the text below) (copied from the plan)

1. **Gate.** The worker stops after step 0 and hands back. Step 1 starts only after the orchestrator has checked the rehearsal.
2. **Stub-scored R3 arm (review A9, finding 3).** If the exact r3 result of a group has `uses_fake_llm`, it counts as not measured: that
   group is left out of the `r4 - r3` difference and of r3's means only, and is named in the report with the reason. The differences
   against random and default keep the group. If the r4 result is ever stub-scored, stop and report. Test for both.
   When the r3 mean covers fewer groups than the others, the table says so, and r3's "best" still uses the shared definition.
3. **Exclusions (M1).** A quote that occurs more than once in its document, and a question tagged with a group other than its
   document's, are excluded for every arm like unresolved quotes, listed by id and reason, and count toward the limit of 7.
   `calibrate` refuses such items, so they must be removed by the adapter, never by loosening the check.
4. **Harness state.** Rounds M1 and R4 are in main. `calibrate` exits 1 after writing when a cell failed; it needs `--out` for a corpus
   that is not the sample one, and `heldout_*` directories are not merged into the report. Rehearsal check: the R3 export run on `samples/`
   must give 0.115 (bge, 0.1146), the R4 run 0.029 (0.0288), default 0.0435, random 0.1041.
5. **Authorship.** The two sentences of `bench/report.py` about who wrote the corpus are for the sample corpus only: the held-out report
   uses section 6's limitation text. Whether that text is true of the set is checked in step 2 against the set's own note, if it has one.
6. Code under test is main at the commit where step 0 ends. `git diff review/R4` for `recommend/`, `analysis/`, `chunking/`, `retrieval/`
   and `rerank/` must be empty there. Nothing else is merged into main until the run is committed.

### 6. Report text, written before the numbers (copied from the plan)

Title: "Held-out test of the recommender". Order: result sentences, table of arms (mean MRR@10, mean regret, top-1, top-3),
table of differences (mean, both intervals, won/tied/lost), table per group (questions, r4 and r3 recommendation, MRR of
each arm, best), exclusions, limitations, commits and fingerprint. `render` picks the sentences, never the worker:
- **Always first:** "The rules were fixed at commit X before this set was opened. In k of N groups they recommend the fixed
  default itself, so there this test cannot separate the two."
- **Against random.** better: "On documents it was not tuned on, the recommender beats a randomly chosen configuration (+d
  MRR@10, 95% interval a to b)." not distinguished: "The recommender is not shown to beat a randomly chosen configuration
  (d, a to b)." worse: "The recommender does worse than a randomly chosen configuration (d, a to b). It should not be relied
  on to choose a configuration."
- **Against the default.** better: "It also beats always using the default (+d, a to b)." same: "It gives the same results as
  always using the default: its advice adds nothing measurable here." not distinguished: "It is not shown to beat always
  using the default (d, a to b); using the default is as good a choice on this evidence." worse: "Always using the default
  would have been better (d, a to b). The exceptions the rules make to it cost quality here."
- **Against the old rules.** better: "The R4 change helped: +d over the previous rules (a to b), as the in-sample analysis
  predicted." not distinguished: "The R4 change is not shown to help on new data (d, a to b), although it did in-sample."
  worse: "The R4 change made results worse on new data (d, a to b). The in-sample gain did not carry over."
- **Limitations, always:** documents and questions were written by an AI agent, not by users, and the author had seen the
  repository's default settings (512/50, hybrid) in CLAUDE.md/AGENTS.md, which could favour the default and therefore R4; N
  groups from one author; short documents; one small embedder; in-memory search, not Postgres; no language model or
  cross-encoder; augmentations not measured; only the 48-cell grid defines "best" and "random".
- **Always last:** "No rule was changed because of this result. The set has now been used, and is no longer held out."

### Added by the step-0 worker, before the set was opened

The plan does not cover these; each is in `bench/heldout.py` and its tests.

1. Fewer than 6 groups in a difference: the same thresholds (0.01 and the interval) decide, and `better` / `worse` read `higher` / `lower`. A `not distinguished` sentence gets "; too few groups for a reliable interval". New sentences:
   - random, higher: "On documents it was not tuned on, the recommender's mean MRR@10 is higher in these N groups than that of a randomly chosen configuration (d, 95% interval a to b; too few groups for a reliable interval)."
   - random, lower: "The recommender's mean MRR@10 is lower in these N groups than that of a randomly chosen configuration (d, a to b; ...). It should not be relied on to choose a configuration."
   - default, higher: "Its mean MRR@10 is higher in these N groups than when the default is always used (d, a to b; ...)."
   - default, lower: the same with "lower", then "The exceptions the rules make to it cost quality here."
   - previous rules, higher: "With the R4 change, mean MRR@10 is higher in these N groups than with the previous rules (d, a to b; ...)."
   - previous rules, lower: the same with "lower", then "The in-sample gain did not carry over."
2. Section 6 has no `same` sentence against random or the previous rules: "The recommender scores the same as a randomly chosen configuration in every group." and "The R4 change makes no difference on new data: both sets of rules score the same in every group."
3. No group measured for a comparison: "No group could be measured against ..."; for the previous rules "The previous rules could not be measured on any group, so the R4 change is not tested here."
4. A group with any failed cell of the 48-cell headline grid leaves every difference, as one with a failed r4, r3 or default cell does (the harness's own rule for its means). A failed stubbed cell changes nothing.
5. "No rule was changed because of this result ..." is the last line of the report. The percentiles of both bootstraps interpolate linearly; each uses its own `random.Random(42)`. `mrr@2000c` has means and group intervals, no verdict.
6. `heldout-report` also needs `--corpus`, `--golden` (checked against the hashes in both results), `--exclusions` and `--set-fingerprint`. `calibrate --recommendations` refuses a file exported for another embedder or other groups.
7. `scripts/adapt_holdout.py` exists already and is run in step 2 whatever the format, so the exclusions are always a file; it writes nothing when more than 7 questions would be left out.

### Step 0: tooling and rehearsal

- Built `bench/heldout.py`, `calibrate --recommendations`, `bench heldout-report`, `scripts/export_recommendations.py`, `scripts/adapt_holdout.py` and `tests/unit/test_heldout.py`; the benchmark report links `heldout-report.md` once it exists. No file under `recommend/`, `analysis/`, `chunking/`, `retrieval/` or `rerank/`, no grid and no committed result changed.
- Rehearsal of step 3 on `samples/` with bge (into `logs/`, not committed; R3 rules from a worktree of `review/R3`): every cell of both runs equals the committed `calibration_bge_v3` and `_v2`. Mean regret as in the `results.json` headline: R4 0.0288, R3 0.1146, default 0.0435, random 0.1041, as expected. With the shared best of section 3: 0.0288, 0.1169, 0.0458, 0.1064 (only the code group's best differs, the exact R4 cell). Mean differences R4 minus random +0.0777, minus default +0.0171, minus R3 +0.0881, recomputed from the raw cells by a separate script. The report regenerates identically.
- The sealed set was not opened.

## HOLDOUT — the one run — DONE

- Features: X-BEN-04, F-REC-06. Results: [heldout-report.md](heldout-report.md), `bench/results/heldout_comparison.json`, `heldout_bge/` (R4 rules), `heldout_bge_rules_v2/` (R3 rules). The set is used and no longer held out.
- Before the run: the orchestrator checked the rehearsal, approved additions 1 and 4 above (wording; a failed headline cell) and pushed 59a96f4, so the method was on record before the set was opened.
- Fingerprint: form A (SHA-256 of the per-file sums, sorted by path) matched `29311434c83255040dc12dfb2fea00deb8891a08344e3038c1ac447d19e56cda` for the sealed set, the copy and the committed bytes.
- Format: the loader's own; nothing renamed, dropped or edited. 20 documents, 4 groups of 5, 105,117 characters; 140 questions, 120 answerable (30 per group). Excluded: none.
- Publication check of the copy: no email address, personal path, key or secret (pattern scan and gitleaks); people appear only as invented initials and role titles, places and companies are invented. The set's own note agrees with the limitations text (AI-written; the author had seen the default settings through `AGENTS.md`); it also saw parts of the sample corpus and the golden loader, recorded in `samples/holdout/README.md`.
- Starts: **one** (2026-12-24 03:57 to 04:01 IST, commit ea55d2f, clean tree), to run the plan's step 3. No crash, no restart, no failed cell, no failed or degraded query. The R3 rules were read from a worktree of `review/R3` (revision 2).
- After the run: `heldout-report` run again from the stored results into a scratch directory gave the same comparison and report, byte for byte. The three mean differences (R4 minus random +0.085, default -0.019, previous rules +0.144), recomputed from the raw cells by a separate script, agree to 1e-12. `docs/benchmark-report.md` gained the one line that links the report.
- No rule, threshold, grid, question or harness file changed after step 0.

## Fix — spending limits and logs (review B3)

- **Retries (MEDIUM):** every send to a paid provider is charged. The caller charges the first; `providers.http.post_json` charges each retry just before sending it, in the same atomic upsert, so a retry past the daily cap is not sent and the usual cap error comes back. Estimates shown to users are calls without retries.
- **Minute limit (MEDIUM):** counted per call as it is made (`usage.RequestMeter`), retries included, so it no longer depends on an estimate. Estimates only refuse early; a preview's is counted by running the chunker with stand-ins (a lower bound for contextual over semantic).
- **LOW:** all passages of one evaluated item hold at most 200,000 characters (requests only); a spending limit is raised by the model metrics instead of becoming a metric error; the provider's error text is no longer stored, shown or logged; the standalone worker installs the log scrubber, has an unpooled ledger and prints no database values.
- API changes: `/evaluate/run`, `/run/batch` and `/chunk-quality` answer 429 (or 400 `request_too_large_for_limit`) instead of 200 with errored metrics when a limit is hit; a request is stopped part-way when it needs more calls than it can have; an oversized context is 422; provider errors read `<provider> returned HTTP <status>`.
- Changed tests: `test_embeddings.py` and `test_augment.py` expected the provider's text in the error; they now expect the status and not the text.
- Not changed: in a benchmark, a cap reached while a cell is chunked or indexed still shows as failed cells (`bench/` was frozen).
- Acceptance: `make check` exit 0 (1599 backend unit tests, 2 frontend). Integration on a separate database: 379 of 380 passed; the one failure was `test_query_api.py`, which also expected the provider's text, updated in the same way; that file then passed (14). 22 new tests (12 unit, 10 integration), all failing before the fix.

## P24a — pipeline graph schema, validation, cost view, linear builder — DONE

- Features: F-PIP-08, F-CST-05, F-UI-38 (pure part). New package `retrivex.pipeline`; `GET /vocabulary` now carries the 7 node config schemas. No route, database or migration change (P24b).
- Acceptance: ruff, mypy and `make check` pass (1726 backend unit tests, 72 new; 2 frontend). No integration run: no database or route changed.
- Deviations/decisions (all additive to the plan's contract):
  - The chunker follows `ChunkConfig`'s rule (overlap at most half of `chunk_size`), not the plan's "< size".
  - `none` is refused in a reranker config; the way to have no reranker is to leave the node out. Values JSONB cannot store (the plan's NUL and surrogates, also non-finite numbers and nesting past 64 levels) are refused.
  - `validate_graph` also takes `parse_graph`'s issues and accepts `graph=None` (too large), so it returns the whole pure report. `parse_graph` replaces an invalid config with the defaults so the structure and the other nodes are still checked; that graph is for checking only.
  - `Issue.field` is relative to `config` (`invalid_config` and node checks), to the node (`invalid_node`), or starts with `settings`.
  - `estimated_cost` also has `prices_verified`.
  - `cost_view` passes `top_k` = the passages that reach the prompt (retriever, reranker `top_k`, generator `context_chunks`) and `avg_chunk_tokens` = min(`chunk_size`, `context_chars`) / 4, because the estimate uses both only for the generation input. It spells every technique the estimate's way: `pipeline_graph_cost` silently ignores what it does not recognise. `cost/estimate.py` is unchanged.
- Follow-ups: P24b adds the database findings (`project_required`, documents, `replaces_project_chunks`) to the report's `errors` and `warnings`. `parent_document` can send passages longer than `chunk_size`, so its generation cost is estimated low. P25 should take the retriever's effective `top_k` from `top_k` null = 5, or the reranker's `top_n`.

## P24b — pipeline storage, versions and API — DONE

- Features: F-PRJ-06, F-PIP-08, F-CST-05. Tables `pipelines`, `pipeline_versions`, `pipeline_runs`, `execution_logs` (migration 0008, with a downgrade); `services/pipeline_store.py`; `/api/v1/pipelines` with `/rules`, `/validate` and `/{id}/versions`. Runs and logs are tables only until P25.
- Acceptance: `make check` and the integration suite (on two throwaway databases, half the files each) pass; 19 new integration tests. The migration test also compares the models with the migrated schema (the SQL-only HNSW indexes are the one known difference).
- Deviations/decisions:
  - `pipeline_runs.mode` defaults to `full` and `execution_logs.level` to `info`; the plan names no defaults.
  - `no_ready_documents` also names each listed document that is not ready (`document_ids.N`), because a run needs every one of them: a warning, an error `for_run`.
  - A node whose config could not be read is not compared with the project's chunks: its error says enough.
  - A graph PATCH is compared with the stored one as JSON, so `1` to `true` is a change.
  - Create and update bodies refuse what the database cannot store (NUL, lone surrogates) as 422 at `body`. To share that rule, `_Strict` became `pipeline.schema.StrictModel`, and the duplicate-id and endpoint checks became `check_references`.
- Follow-ups: P25 calls `pipeline_store.validate(..., for_run=True)` with `{nodes, edges, settings}` and should take the pipeline row lock (`get_pipeline(lock=True)`) before it inserts a run. P26 adds the `preset_id` foreign key and a `preset_id` argument to `create`.

## R5a — cost request bounds and the small retrieval fixes (reviews A3-1, A5, B1) — DONE

- **A3-1 (HIGH):** `/cost/compare` takes at most **20** configs; a cost request body is at most 64 KB. Both refusals are 422 (the body one in the middleware, `details.reason = request_too_large`; other routes still answer 413). The other two cost routes have no unbounded list (`augmentation` holds 3 at most), and pipeline graphs are already limited to 30 nodes.
- **MMR (B1-1):** the pool is `max(fetch_k, 2 * top_k)`, so behind a reranker it no longer returns the semantic set. A small `fetch_k` therefore no longer cuts the result below `top_k`; the contract case that expected 3 of 10 now expects 10, and still checks that an index smaller than `top_k` returns everything.
- **Any script (B1-3, A5-6):** BM25 (memory backend and reranker) takes its words from `retrieval/tokens.py`: letters, digits and marks of any script, Chinese, Japanese and Korean as overlapping pairs; ASCII text gives the same tokens as before. A query with no searchable term makes keyword and hybrid `degraded`, and the BM25 reranker `degraded` (a new rerank status) with no score and the input order; a cascade reports that stage as `degraded`.
- **Listwise parser (B1-4):** a `>` chain (with `=` for ties) is read before any comma list.
- **Sweep spec (A5-7):** with a reranker, `candidates` below `depth` is refused.
- **Postgres compounds (B1-5), real:** `to_tsvector('english','client.connect(x)') @@ to_tsquery('english','connect')` is false. **Migration 0009** adds `retrivex_compound_parts`, and `chunks.tsv` also indexes the parts of tokens joined by `. / @ \`; the query is split the same way. Text without such a token has the same `tsv` as before. The migration rewrites the `chunks` table.
- **Ties (B1-6):** Postgres orders equal scores by (`document_id`, `chunk_index`), and hybrid, sentence window and ensemble keep that order instead of the random chunk id. The memory backend is unchanged.
- **Published figures:** only the Postgres column of the parity tables moved (items B1-5 and B1-6 together; not separated). MRR@10, keyword 0.753 to 0.769 (both embedders); hybrid, hash 0.674 to 0.683; hybrid, bge 0.852 to 0.866. The largest memory minus Postgres difference goes from +0.031 to +0.014. Recall@10 and hit@10 are the same. The report's MMR sentence about the product's pool was reworded. The hash default sweep, calibration (against `calibration_v3`) and contextual A/B were run again into `logs/` and have no difference apart from timings and the commit; they were not republished. No bge sweep was re-run: the pool of every sweep cell is already at least twice its `top_k`, and the corpus is ASCII.
- **Not changed, known limits:**
  - The hash embedder still reads ASCII `[a-z0-9]+` only. Changing it would change stored vectors under the same model id, so its semantic leg cannot tell texts in other scripts apart.
  - Postgres still reads a run of Chinese or Japanese as one word, so the product's keyword search matches only the whole run.
- Acceptance: `make check` (1755 backend unit tests, 2 frontend). Integration on two throwaway databases, half the files each: 410 passed (216 and 194). The parity commands were those of M1 section 6, against a throwaway database instead of `retrivex_test`.

## R5b — fixes: recommender wording, AI and evaluation jobs, cap while indexing — DONE

- Recommender (review A9; wording, guide and report only: no rule, threshold, grid or question changed):
  - Beside "no reranker", `lost_in_middle` and `diversity` are called optional, unmeasured re-orderings (reasons, summary, `none` description, guide entry).
  - The guide's chunking tree follows the engine: every leaf can be the primary, and the three that follow stated requirements say they were not measured.
  - A size change that a rule or modifier would have made is stated in the pick's reasons (D30 updated). The 0.5 confidence no longer says that no rule matched.
  - A report of another corpus has no sample-only sentences, and `calibrate` and `parity` record its labels as `not recorded (another corpus)`. The committed report renders byte for byte as before.
  - Finding 3 (a stub-scored R3 arm in the held-out comparison): documented only. It was already handled before the set was opened (HOLDOUT.md section 1b, `bench/heldout.py`). The held-out test was not rerun.
- LLM selector: the rerank stage follows the embedding model that is chosen, so a word-based reranker is never paired with a neural one. Also found and fixed: a model id with capitals (`all-MiniLM-L6-v2`, `BAAI/...`) was rejected as unknown.
- A7 LOW (8 to 12): one queued or running AI analysis, synthesis and self-test per project (409, project row lock, no migration); the final write of an evaluation or benchmark holds the job's lease; deleting a project cancels its jobs, and a sweep waits for each cell's record before it starts the next; a reply with nothing usable is `source: fallback`; an evaluation whose chunk ids changed is `failed` with `summary.index_changed`.
- Spending cap: reached while a sweep indexes, the run fails with the cap's error, as it does while cells are evaluated (it used to show failed cells).
- Lone surrogates: an unknown body key was already 422 on every POST route tried. An error that quoted the request (an unknown chunking method) was a 500; `error_response` now replaces the characters.
- Acceptance: `make check` passes (1763 backend unit tests, 2 frontend); integration 409 of 409 on two throwaway databases, half the files each, and the files touched by the last selector edit again (24).
- Follow-ups: `POST /rerank` still answers 500 when a document's `metadata` holds a lone surrogate, because it is echoed in a successful reply (rerank files were outside this round). A benchmark of a user's own dataset still has `label_source` "agent-curated (not human labels)".

## R7 — chunking: models, storage and preview (review A2) — DONE

- **A2-1 (HIGH):** a contextual chunk is labelled from the first character it does not share with the chunk before it. With the A/B config, 26 of the 66 chunks of the sample corpus had the label of the section before their heading (checked against the pre-overlap spans; now 0). No chunk span changes.
- **A2-2:** a document with a failed or empty model context is stored under another hash, so the next run does it again; the run is `partial` and the file entry has `context_failures`. The retry calls the model again for every chunk of that document.
- **A2-3:** no migration. Queueing locks the project row. Writing a document's chunks locks the job's lease and the document row and rechecks the text, so a cancelled, requeued or overtaken run writes nothing.
- **A2-4:** similar search sets `hnsw.iterative_scan`, shared with `PgSearchBackend`. On the dev image the symptom cannot occur: pgvector 1.0 defaults to `strict_order`, and see the follow-up below.
- **A2-5: documented, not fixed** (orchestrator's decision). Semantic chunking splits only where a distance is strictly above the percentile; when the largest distance is tied, only `chunk_size` cuts. The recommender's rules were fixed on the default sweep, which includes semantic-512, so changing the rule would move the evidence base. Noted in `chunking/semantic.py` and pinned by a test.
- **A2-6:** the chunk job's result has `truncated_chunks`: chunks longer than a local model reads (256 tokens for MiniLM, 512 for bge), whose vector covers the start only.
- **A2-7:** a `code` file is not scanned for fences, and a `md`, `txt`, `pdf`, `docx` or `html` document is not taken for a source file because a line reads like a definition. **A2-8:** a decorator over several lines stays with its definition.
- **A2-9:** the preview takes `document_id` (instead of `text`) and `embedding_model`; with a document it has the run's text, file type, PDF headings, title and embedding model.
- **A2-10:** semantic cuts a long run between lines before cutting inside a token. **A2-11:** `embed-v4` resolves to `embed-v4.0`. **A2-12:** the context cache key has the title, section and lead.
- **Behaviour:** stored chunks are not recomputed until a run with `force`.
- **A2-7, A2-8, A2-10 and published results:** they stand. Every strategy over `samples/corpus` and `samples/holdout/corpus` (with and without `file_type`) gives the same chunk spans and metadata before and after, except the contextual labels of A2-1. The held-out test was not run.

Regenerated `contextual_ab` and `contextual_ab_bge` (`retrivex bench ab`, at d6d0353) and the report; 6 of 12 cells moved in each, all contextual; plain cells are identical; no failed cell.

| A/B, contextual chunks, MRR@10 (old → new) | hash | bge |
|---|---|---|
| semantic, none | .635 → .647 | .712 → .785 |
| semantic, bm25 | .753 → .778 | .759 → .770 |
| keyword, none | .787 → .795 | .787 → .795 |
| keyword, bm25 | .757 → .759 | .757 → .759 |
| hybrid, none | .729 → .738 | .819 → .853 |
| hybrid, bm25 | .787 → .790 | .758 → .759 |

| A/B, contextual chunks, other (old → new) | hash | bge |
|---|---|---|
| failure@20, semantic none (relative reduction) | 13.3% → 12.0% (+13% → +22%) | unchanged |
| failure@20, semantic bm25 | 8.0% → 4.0% (+0% → +50%) | unchanged |
| failure@20, hybrid none | 4.0% → 4.7% (+45% → +36%), **worse** | unchanged |
| failure@20, hybrid none, group support | 0.0% → 3.1%, **worse** | — |
| recall@5, semantic none | unchanged | .847 → .907 |
| recall@5, semantic bm25 | .873 → .913 | .947 → .967 |
| recall@5, keyword none | .907 → .913 | .907 → .913 |
| recall@5, hybrid none | .840 → .847 | .947 → .967 |
| recall@5, hybrid bm25 | .927 → .933 | unchanged |

**Conclusions: unchanged.** bge still "cannot discriminate"; hash still has 3 of 6 arms that cannot. With bge, contextual is still below plain in MRR@10 for semantic and hybrid without a reranker and hybrid with one, by much less (semantic none: .712 → .785 against .827 plain). The report gained one paragraph saying the contextual "after" figures of the second-review table include this correction.

Follow-ups:
- **Vector search does not use the HNSW indexes on PostgreSQL 16** (found while testing A2-4, not changed): an `ORDER BY` with a tie-break column after the distance cannot use an HNSW scan there, so `search_similar` and `PgSearchBackend.vector_search` sort every matching row. Results are exact, the cost grows with the project, and `/chunks/similar` still answers `index: "hnsw"`.
- Benchmark sweeps and dataset benchmarks still do not pass `file_type` to the chunkers, so for the A2-7 cases their `code_aware` chunks differ from a project run's.

## R6a

Fix round for the cost findings of review A3 (A3-2 to A3-9). No migration (0010 not taken), no recommender rule changed, held-out test not run, `bench/results/` and the benchmark report untouched. The repo commits no OpenAPI or TypeScript client, so there is none to regenerate.

- **A3-2:** contextual input per chunk is (min(document, `contextual_max_doc_chars`) + chunk + 600 prompt characters) / 4, checked against the prompts `chunk_contextual` really builds, for 8k and 200k documents.
- **A3-3:** `cost/rerank.py` prices by method: bm25, flashrank, rrf, cross_encoder, bge = 0; pointwise and listwise by calls and tokens at the reranker's model (else the utility model); diversity by its embeddings; lost_in_middle, contextual and cascade by what they wrap; cohere the flat $0.001. `rerank: bool` on the API and in the sweep still means the flat fee.
- **A3-4, A3-9 (parent_document):** `pipeline_graph_cost` derives the passages from retriever `top_k`, reranker `top_n`/`top_k`, `context_chunks`, `context_chars`, `chunk_size` and, for parent_document and sentence_window, the wider passage. `cost_view` now passes the node configs through, so there is one computation.
- **A3-5:** `primary`, `augmentation` as a string and digit strings are read; an unknown technique is `unpriced` (`UNKNOWN_TECHNIQUE`); an unusable number is priced at the default with a note.
- **A3-6:** contexts and augmentations are priced at the utility model (`llm_model` setting). `/cost/estimate-ingestion` uses it unless the request names `llm_model`. `/cost/compare` prices contexts and augmentations at it; the config's `llm_model` is the generator's.
- **A3-7:** embedding tokens include overlap, both semantic passes, sentence-window repeats and the contexts. `estimated_tokens` stays chars / 4.
- **A3-8:** no `usage` in a reply, or a failed paid augmentation call, gives cost None; an unusable reply keeps its known cost. Diversity and the embeddings made during retrieval are now counted (estimated tokens).
- **A3-9:** `doc_char_count` ≤ 10^12 and `avg_chunk_tokens` ≤ 10^6 (422); a paid amount never rounds to 0.

Test expectations changed, because they asserted the old formulas: the three worked examples in `test_cost.py` (overlap now embedded; contextual 300 input tokens; 5 passages of 128 tokens, not 200), `test_cost_api.py::test_estimate_ingestion`, four `test_pipeline_validate.py` tests (they now read what is priced from `pipeline_graph_cost`, not from the view), and `test_recommend.py::test_no_reranker_carries_no_rerank_fee` (an offline reranker costs 0).

Follow-ups, not changed here:
- Done when R6 was merged: `recommend/stages.py` and `recommend/vocabulary.py` now say contextual costs "about 2 to 9 USD per million document tokens" (was 1.02): 1.67 for 1,000-character documents to 8.69 for long ones at gpt-4o-mini prices, chunks of 512/50. Wording only.
- The sweep (`bench/sweep.py`) still charges offline rerankers the flat fee; change it at the next re-measure.
- A failed call of the answer generator, the judge or an LLM reranker still adds 0 to the trace.
- `Volume` has no document count, so contextual cost is over-estimated for many short documents.
- The estimate API has no chunking method or reranker method fields.

## P25a — Pipeline execution engine and shared services — DONE

Features: F-PIP-01, F-PIP-10 (engine), F-CHK-16 (shared chunking). Nothing runs a pipeline yet: executors, the job and the run endpoints are P25b; resume, single step and `/pipeline/execute` are P25c.

- `pipeline/runner.py`: `run_graph` starts a node when its own parent ends, keeps siblings going past a failure (descendants `skipped` with `blocked_by`), holds embedder, retriever, reranker and generator nodes to 5 at once, and saves all states after every change. A state change and its save are one step under one lock, so a saved `completed` node always has its checkpoint saved with it.
- `chunking_service.ensure_chunks(ctx, project_id, config, embedder, llm, *, document_ids=None, force=False, on_progress=None)`: extracted from `run_project_chunking`, which calls it. The `project.chunk` result and progress messages are unchanged and `test_chunk_run.py` is unmodified.
- `embedding_service`: `embed_missing`, `count_embedded`, `count_chunks` take `document_ids`.
- `services/index_guard.require_idle_index`: one chunk or pipeline job per project.
- `generate_answer(..., instructions=)` and the documented `answer.owner_template`.

Acceptance: `make check` green (1864 backend unit tests, 2 deselected; 2 frontend tests). 274 integration tests passed in the files touching chunking, embedding, jobs, query, generation and evaluation; the whole `make test-int` suite was left to the orchestrator (shared machine).

Deviations/decisions:
- The guard locks the project row `FOR NO KEY UPDATE`, as `refuse_second_job` and the old chunk check did, not `FOR UPDATE`, which would block rows that reference the project.
- The 409 for a chunk run keeps its message; its `details` gain `reason: "index_busy"`.
- An `AppError` without a `details.reason` is recorded with its lower-cased error code and its own message, not as `internal_error`: the message is already written for users. Database errors are `database_error`.
- A failed node has `cost_usd` None (unknown): it may have paid for a call before failing. A node that never ran has 0.
- `run_graph(done=)` takes the earlier states (`{node_id: NodeState}`), not just ids, so that reused nodes keep their output.
- Added `tests/integration/test_pipeline_services.py` (not in the plan): the document filters and the guard have no caller until P25b.

Follow-ups:
- P25b: `project_jobs.cancel_project_jobs` cancels any job whose payload has the project id, so deleting a project cancels its pipeline run (the plan expects the next node to fail with `project_missing`).

## R6b — Fix round: evaluation and judges (review A4) — DONE

Features: F-EVL-01, F-EVL-02, F-EVL-03, F-EVL-04, F-EVL-09 (fixes). Findings A4-1 to A4-11 are fixed, each with a
test in `tests/unit/test_eval_judges.py` or `tests/integration/test_eval_judges.py` that fails on the code before it.

Acceptance: `make check` green (1853 backend unit, 2 frontend); 212 integration tests in the 12 affected files pass on
the final code. The full integration suite and the held-out test were not run. No migration. There is no committed API client to regenerate. No published figure can move:
the metric functions the benchmark imports are unchanged.

Deviations/decisions:
- **One grader per run** (A4-1, A4-4): claims and the judge use the server's configured language model, or the new
  optional `grader_model` of `POST /evaluations` (422 without a generation section). Answer relevancy uses the
  project's embedding model, whatever a side retrieves with. `summary.grading` records both; rows record the
  providers. `/pipeline-test` and `/evaluate` are unchanged.
- **Verdicts** (A4-2) are yes, no or unknown; one unknown verdict makes that item's metric `error`. A verdict call may
  now use 512 tokens, so a model that thinks first can finish.
- **Cost** (A4-5): item and run cost include the claim and relevancy calls. An unknown cost makes the item's cost
  null and the run's `total_cost_usd` null (now nullable); `summary.priced_cost_usd` is the known part.
- **Means** (A4-6): `aggregate_scores` cover answerable items; unanswerable ones are in
  `summary.unanswerable_scores`. Runs stored before this round averaged both.
- **Depth** (A4-7): ten results are ranked for scoring where that leaves the returned ones as they are: semantic,
  keyword, hybrid, metadata_filter, parent_document (also with hyde or query expansion), mmr with fetch_k >= 20,
  ensemble with fetch_k >= 10, and rerankers over their own candidates. Not for multi-query, sentence_window or
  lost_in_middle: metrics deeper than their ranking are omitted. The answer model still gets the configured results;
  a parent_document result now carries `metadata.first_child_rank`, which says where that list ends.
  `summary.ranked_depth` is the shallowest depth of a side.
- **Over-long items** (A4-11) are item errors, found before retrieval and generation, at cost 0.

Follow-ups:
- A failed or cancelled run still shows `total_cost_usd` 0: the column is not nullable and is written when the run
  completes.
- Dataset upload accepts items longer than the metrics take; it could refuse them there.

## P28a — Payloads for the UI and the committed API contract — DONE

Features: X-CT-01 (backend part), payload fixes for F-UI-*. Phase plan `P28.md` section 4 "P28a". No migration, no recommender rule changed, held-out test not run.

- **Picks:** `recommend/choices.py` (`choices_from`, `brief`). Analyses (per file and corpus) and the stored analysis carry `choices`; `POST /projects/{id}/recommend` refreshes `recommended_config` and `choices` with the recommendation.
- **One chunk size:** `recommended_config` and `reasoning` come from the recommender's chunking and embedding primaries; the plain decision is used only when the recommendation failed.
- **Compact corpus files:** `files[].pipeline_recommendation` is `{status, error, confidence}` and has no `profile_metrics` (about 25 KB per file becomes under 2 KB for the whole file entry).
- **Types:** `CorpusFile`, `PipelineChoices`, `ProjectAnalysisOut`, `ContentProfileOut`, `AiSelectionOut`; `Priority` and `Budget` moved to `schemas/common.py`. Stored JSON of another shape is answered as null with `analysis_outdated: true` and the project id is logged.
- **`GET /vocabulary`:** `limits`, `file_types`, `llm`.
- **Contract:** `retrivex openapi [--out]`, `make contract-gen` (writes `frontend/src/lib/api/{openapi.json,schema.d.ts}`), `make contract` (in `make check`). New dev dependency: `openapi-typescript`.

Acceptance: `make check` green (1907 backend unit, 2 frontend); 85 integration tests in the 7 files that touch these payloads, and the CLI, recommendation and analysis files again on the final code. The full integration suite and `pnpm build` were not run.

Deviations/decisions:
- The contract step of P28b (CLI command, generated files, Makefile targets, `test_openapi_cli.py`) was built here, because later merges regenerate the files. P28b starts at the proxy and client.
- `test_openapi_cli.py` also fails when the committed `openapi.json` is stale, so CI without node catches it. `schema.d.ts` is checked by `make contract` only.
- `RecommendationOut.file_count` is new (an analysis already sent it; the typed field would have dropped it) and is left out when unset.
- `AiSelectionOut` needs only `source`; its other keys default, because a stored selection is kept across later rule analyses. All keys are still in every answer.
- An analysis stored before this phase has no `choices`, so it is reported as outdated until the project is analysed or recommended again.
- Expectations changed, as the plan allows: the `rule_id` assertion in `test_analysis.py` and the markdown guide's chunking method in `test_analyze_api.py` (`heading_based` was the plain decision; the recommender picks `recursive`).

Follow-ups:
- A queued analysis job's `result` is the raw dict: the same files as the inline answer, plus the corpus `profile_metrics`. `JobOut.result` is untyped, so the UI has to cast it.

## R6c — retrieval, benchmark and error items — DONE

Features: F-RET-01, F-RET-02, F-CHK-13, F-EVL-10, F-PRJ-11, X-BEN-01. No migration, no API schema change, no new dependency.

- **Vector search uses the HNSW indexes again.** The inner query orders by the distance alone (the tie-break moved outside), with the query vector as an InitPlan: under a generic plan the cast was evaluated per row (1138 ms against 30 ms on 12,000 rows). Used by `PgSearchBackend.vector_search` and similar search.
- **What is guaranteed.** Up to 10,000 candidate chunks (and for unindexed dimensions) the ranking is exact, ties ordered by (document_id, chunk_index, id), also at the cut-off. Above that HNSW is approximate: a true top-k chunk can be missed; results repeat for an unchanged index. The index is asked for k+10 rows; if it returns fewer, or the cut falls inside a tie, the exact scan answers. A large tie group the index only partly returns may not be detected. "Shorter is the start of a longer one" holds where promised (same candidate pool), not across different `k` of `vector_search` above the threshold.
- `hnsw.iterative_scan = relaxed_order` for the index search: filtered recall with `strict_order` was poor (0.80-0.84 at k=200 for a small share of the index, 0.95-0.99 relaxed). `ef_search` is 200.
- `/chunks/similar` reports the search that ran (`hnsw` or `exact`). One existing assertion changed on purpose: the small project in `test_chunk_run.py` now expects `exact`. D16 has one added sentence.
- **Parity figures do not move:** the parity command with hash and bge embeddings gives tables identical to `bench/results/parity{,_bge}`.
- **`file_type` in benchmarks.** Corpus benchmarks now pass it; dataset benchmarks already did. `samples/corpus`: 351 document-configuration pairs, no difference with and without it, so those results stand.
- **`/rerank`** answers 422 for text or metadata that cannot be sent back (lone surrogate, or metadata nested over 100 deep) instead of 500.
- **Label source:** a user's dataset is `user-supplied`, `machine-generated ... (synthetic)` or both, from its items' `source`. The committed report renders byte for byte as before.
- **422 lists** hold 20 errors plus `details.omitted`; quoted keys are cut at 100 characters and messages at 500. Rerank parameter errors and golden-line errors are bounded too.

Follow-ups:
- `samples/holdout/corpus` chunks differ with and without `file_type` (54 of 780 pairs, `contextual` and `heading_based` on `.py` files, where `#` comments were read as headings). The committed `bench/results/heldout_*` were measured without it, so a re-run at this code would chunk those cells differently. They stay as the record of what ran; the held-out test was not run.

## P25b — pipeline node executors, run job and run endpoints — DONE

Features: F-PIP-01 to F-PIP-07, F-PRJ-08, F-CHK-16. No migration, no new dependency. New routes, so the committed API
contract has to be regenerated: `POST` and `GET /pipelines/{id}/runs`, `GET /pipelines/{id}/runs/{run_id}`.

- `pipeline/nodes.py`: `execute(node, ctx, job)`, one executor per node type, and `dump_chunks`, `load_chunks`,
  `load_value(node_type, checkpoint)` and `index_fingerprint(session, project_id, document_ids)` for resume.
- `services/pipeline_service.py`: `start_run`, the `pipeline.run` job (`run_pipeline`, `DbRunStore`), the hook that
  settles a run whose job was cancelled or lost, `run_output`, `list_runs`, `get_run`.
- `call_estimates.pipeline_calls(settings, project, graph, facts, nodes=None)` with `DocumentFacts`.
- `pipeline/schema.py`: `children_of`, `retrieval_depth`. `RunContext.locks`; `count_truncated(document_ids=)`.

Acceptance: `tests/integration/test_pipeline_runs.py`, `tests/unit/test_pipeline_calls.py`.

Deviations and decisions:
- **Vector store output** says `ann_index` (an index exists for the dimension) and `exact_scan_max_chunks`, not the
  planned `index: hnsw|exact`: since R6c a search over fewer chunks, or filtered to fewer, is exact.
- **A partial chunk run** (chunks without their model-written context) completes the chunker node with
  `output.status = "partial"`, `context_failures` and a note; its cost is null on a paid model. Truncated chunks
  depend on the model and are reported by the embedder node (`truncated_chunks`, `status`).
- A node's cost is null when unknown; then the run's `total_cost_usd` is null too.
- The pipeline becomes `failed` for a cancelled run (it has no `cancelled` status), and keeps `draft` if it was
  edited after the run was queued.
- A retriever always filters by the documents of the source node, in `project` mode the ones ready when it ran.
- Two embedders of one model in a graph take turns, so no chunk is embedded or paid for twice.
- The schemas are `PipelineRun*`: `schemas.evaluate` already has `RunRequest` and `RunOut`.
- `start_run` has no `node_id` yet; P25c adds it.

Follow-ups:
- `embed_missing` records why a batch failed, but the node only says how many chunks have no vector.
- A progress message "done" is often replaced by the next node's "running" before a client polls it.

## P28b — API proxy, typed client, upload, job events, session redirect — DONE

Features: X-CT-01 (frontend part), F-UI-01 to F-UI-03 (client side). Phase plan `P28.md` section 4 "P28b" and section 5. No backend, schema or contract change. No page was built (P28c).

- **Proxy:** `server/api-proxy.ts` (`proxyRequest`) behind `app/api/v1/[...path]/route.ts`, with the rules of section 5. `proxy.ts` sends a visitor without a session cookie to `/login?next=...`; its matcher excludes `/api`.
- **Client:** `lib/api/client.ts` (`api`, `$api`, `toApiError`), `errors.ts` (`ApiError`), `query-client.ts` (`getQueryClient`, `makeQueryClient`), `upload.ts` (`uploadFiles`), `types.ts`; `lib/sse.ts` (`useJobEvents`), `lib/safe-next.ts` (`safeNext`), `lib/session.ts`; `components/ui/toast.ts` (`toast`).
- **New runtime dependencies:** `@tanstack/react-query`, `openapi-fetch`, `openapi-react-query`, `sonner`.
- **New settings (web server):** `RETRIVEX_WEB_TRUSTED_PROXY` (default false), `RETRIVEX_WEB_API_TIMEOUT_SECONDS` (default and maximum 300). `RETRIVEX_API_URL` defaults to `http://127.0.0.1:8000`.

Acceptance: `make check` green (1933 backend unit, 178 frontend tests); `pnpm build`. By hand on the production build against a local API and `rtx_p28_1`, with curl through the web port: register 201, login with the cookie, `/auth/me` 200 and 401, a small and a 12 MB upload 201, a `project.chunk` job's events arriving one by one with gzip offered, a 12 MB chunked body with the same hash, a client abort closing the upstream, traversal and encoded-separator paths refused, 502 with nothing listening. No browser was used. `make test-int` was not run (no API change).

Deviations/decisions:
- **A lost 401 is asked for again.** The API refuses an upload without a session before reading it and closes the connection, so `fetch` lost the 401 and the user was told the file might be too large (seen 5 times in 5 with 12 MB). After a broken multipart upload the proxy now calls `GET /auth/me` and passes a 401 on; otherwise the "upload was interrupted" message stands.
- Stricter than section 5: paths whose decoded form has a `.` or `..` segment or a control character are 404 in the proxy; `safeNext` also refuses backslashes, control characters and a normalised `//` path, and returns the normalised path.
- An upstream 5xx that is not JSON is replaced by the envelope (it could name internal hosts). An answer without `Cache-Control` gets `private, no-cache`; `nosniff` is always set.
- The timeout counts from the end of the request body to the first response byte, so slow uploads and event streams are not cut.
- `components/ui/toast.ts`, listed under P28c, was made here because mutation errors toast; P28c mounts `<Toaster />` and the query provider (`getQueryClient`).
- `useJobEvents` reopens a refused stream for a still-running job up to 5 times, 2 s apart, so a short API restart does not end live progress.

Follow-ups:
- P28c: the error type of `$api` hooks is the contract's 422 body; narrow with `toApiError`. Read `GET /auth/me` with `meta: { anonymous: true }`. Run `uploadFiles` inside `useMutation`, so a 401 leads to the login page.
- Without `RETRIVEX_WEB_TRUSTED_PROXY`, all visitors share one login throttle (note for P38).
- Next itself answers 500 for a path with a bad escape (`/api/v1/x/%zz`) before any handler runs; the body says only "Internal Server Error". Next also rewrites `%20` in a query string as `+`, which the API reads the same.

## F1 — fixes: proxy and API client (review F1) — DONE

Findings 1, 2, 4, 5, 6, 7 and part of 8 of the frontend-base review. Finding 3 belongs to P28c, finding 9 to P38. No backend, schema, contract or dependency change.

- **Uploads longer than 5 minutes (1).** Node's HTTP server limits the time to receive a whole request (300 s) and `next start` has no option for it. `frontend/server-preload.mjs` raises it to 1 hour (a 500 MB batch at 2 Mbit/s takes about 35 minutes) and leaves the 60 s header limit; `pnpm start` loads it with `node --import`. New setting `RETRIVEX_WEB_REQUEST_TIMEOUT_SECONDS` (default 3600, in `.env.example`; process environment only; 0 or nonsense gives the default). This corrects the P28b statement that slow uploads are not cut.
- **Event streams (2).** At most 2 open streams per tab. Further jobs are polled every 3 s (`connected: false`; not while the tab is hidden) and take over a stream when one frees. Hooks on one job share it. Many tabs can still use up the browser's six connections: HTTP/2 in production (P38).
- **API away (4).** `useJobEvents` no longer gives up: it waits 2, 4, 8, 16, then 30 s, tries at once on `online` or when the tab is shown, and clears the error on recovery. It stops on 401, 403 and 404. This replaces P28b's limit of 5 attempts.
- **Retries (5).** `ApiError` has `method`; only GET and HEAD are sent again, never an unknown method.
- **Cut request bodies (6).** A JSON request is told "The request was interrupted. It may be over the size limit.", an upload keeps its wording, and both get "The API could not be reached." when the follow-up question gets no answer. Only an upload is given the recovered 401. A body shorter than its `Content-Length` gets "The request was cut short.".
- **Cut answers (7).** JSON answers are read in the client's middleware: a cut one is `NETWORK` (so a GET is retried), an unreadable one an `ApiError`. Other `parseAs` values and event streams are not read ahead.
- **Two session cookies (8, part).** Two that differ are not sent at all. So a planted cookie now makes sign-in bounce back to the login page instead of working in the attacker's account.

Acceptance: `make check` green (1937 backend unit, 219 frontend tests); `pnpm build`. The new behaviour tests failed on the old code first. By hand on the production build, against a fake upstream without a request limit:
- 345 s upload, default settings: `next start` without the preload 408 at 329 s; `pnpm start` 201 at 347 s.
- 45 s upload, `pnpm start`: limit 2 s gives 408 at 29 s (Node checks every 30 s), limit 120 s gives 201.
- The same pair against a standalone build (`NEXT_PRIVATE_STANDALONE=true pnpm build`, `node --import ./server-preload.mjs server.js`): 408 at 29 s and 201.

One `make check` run failed on `test_large_input_is_fast` (`semantic took 2.24s`) at a load average of about 24 on 16 cores; the file passed alone and the second full run was green.

Changed expectations in existing tests: in `sse.test.tsx` the reconnect test now expects 4 streams, not 6 (and is renamed), and hooks are unmounted after each test; in `query-client.test.ts` the error helper now sets `method: "GET"`.

Not verified: no real browser (the hook ran only against a fake `EventSource` in jsdom); no upload near 500 MB or near the hour; no reverse proxy, TLS or HTTP/2; `make test-int` not run.

Follow-ups:
- P38: copy `frontend/server-preload.mjs` next to the standalone `server.js` (the standalone output does not include it) and start with `node --import ./server-preload.mjs server.js`. Without it uploads are cut again after 5 minutes.
- P38: the reverse proxy needs its own limits for uploads that allow them, and an idle timeout for request bodies (a stalled one may now hold a connection for an hour); HTTP/2; refuse absolute-form requests (9).
- P38 or a backend phase: name the cookie `__Host-retrivex_session` when `Secure` (API, proxy and `src/proxy.ts`).
- Tests that render `useJobEvents` must call Testing Library's `cleanup()` after each test (`globals: false` gives no automatic one), because streams are shared across hooks.
- `next dev` keeps the 300 s limit.

## P28c — Design system, shell and auth pages — DONE

Features: F-UI-01, F-UI-02, F-UI-03, login and register; X-CT-01 complete. Phase plan `P28.md` section 4 "P28c" and section 10. No backend, schema or contract change.

- **Tokens:** `app/globals.css`, light and dark through `light-dark()`; Tailwind's default palette is removed, so only the tokens exist. `page` (1200 px column) and `link` utilities.
- **Components:** every name and prop of the section 10 tables, in `components/ui/` and `components/`; `lib/format.ts`; `lib/theme.ts`.
- **Shell:** layout (Geist from the `geist` package, theme script, skip link, navigation, toasts, query provider), `not-found`, `error`, `global-error`, `/`, `/login`, `/register`. Scaffold SVGs deleted.
- **Headers:** CSP without a nonce, `nosniff`, `Referrer-Policy: same-origin`, no `X-Powered-By`.
- **After sign-out (review F1):** sign-out clears the query cache, and a page restored from the back/forward cache is loaded again.
- **New runtime dependencies** (all of the P28c list, so later phases do not touch the lockfile): `radix-ui`, `lucide-react`, `geist`, `fflate`, `@xyflow/react`, `zustand`, `recharts`, `react-is`.

Acceptance: `make check` green (backend 1933 passed, 2 deselected; frontend 209 passed in 16 files); `pnpm build`. By hand on the production build (web 3128, API 8128, database `rtx_p28_1`): with curl through the web port, register 201, sign-in with the cookie, `/auth/me` 200, a 12,150,000-byte text upload 201 with the same SHA-256, a POST without `Origin` 403, a chunk job's events arriving one by one with `curl -N` and gzip offered (queued, running, completed; a second job cancelled), the security headers, `/`, `/login`, `/register`, a 404, and `/dashboard` and `/projects/abc?x=1&y=2` redirecting to `/login?next=...`. These curl checks ran before the last component fixes, which touch no server code. In headless Chrome: screenshots of `/`, `/login`, `/register`, not-found and a temporary page with every component (not committed), light and dark at 360 and 1280 px, no horizontal page scroll, no CSP violation; skip link and Tab order; theme chosen by keyboard, kept over a reload with `data-theme` set before `<body>`; register then sign-in to `next`; dialog, drawer, confirm and menu focus and Escape; Back after sign-out (restored from the cache, reloaded, no account shown). `make test-int` was not run (no API change).

Not verified: a screen reader; Firefox and Safari; `global-error` and `error` in a browser; a real touch device.

Deviations/decisions:
- Registering signs in straight away and goes to `next` (the API's register does not sign in).
- `Button` is `type="button"` unless told otherwise. A loading button uses `aria-disabled`, so it keeps the focus.
- `ScoreBar` takes a score from 0 to 1; its default bands are the spec's (0.8 high, 0.6 medium).
- `Th` takes `sort` as `ascending | descending | none`, and `numeric` to stand right-aligned above numeric cells (otherwise left; browsers centre heads by default). `LoadingState` is three skeleton lines with a screen-reader label.
- Besides the listed files: `components/ui/overlay.ts` (close on hide, focus return), `components/theme-script.tsx`, `lib/theme.ts`. `vitest.setup.ts` now unmounts after each test.
- The title is "Retrivex - RAG Visualization" by default and "%s | Retrivex" per page. No page transition.
- No P28b behaviour changed; only the comment in `lib/session.ts` was corrected.

Follow-ups for later phases:
- Wrap a page in `<div className="page">` and start it with `PageHeader`; the builder leaves `page` out. `main` is in the layout.
- `cn` does not merge classes: a `className` must not repeat a property the component already sets.
- A mutation whose error is shown in place (including `ConfirmDialog`'s `onConfirm`) needs `meta: { silent: true }`, or it also toasts.
- A `Tooltip` child and a `Menu` trigger must be one element that takes a ref. Give every `Table` an `aria-label` or a caption.
- Overlays close themselves when their page is hidden; page state survives, so effects must be safe to run twice.
- Until the other pages exist, the navigation's links prefetch them and get 404 (visible in the browser console only).
- `favicon.ico` is still the scaffold's.
- A page restored by Back may show for an instant before it reloads.
- `make check` type-checks without a build, so Next's generated helpers (`LayoutProps`, `PageProps`, `RouteContext`) fail in a clean checkout: type props by hand (the scaffold layout used one; replaced).

## P25c — resume, single step and stateless execute — DONE

Features: F-PRJ-07, F-PRJ-09, F-PIP-09, F-PIP-10. No migration, no new dependency; API contract regenerated.
Routes (all 202, all `limit_model_calls`): `POST /pipelines/{id}/runs/{run_id}/resume`,
`POST /pipelines/{id}/nodes/{node_id}/run`, `POST /pipeline/execute` (job `pipeline.execute`).

- `services/pipeline_service.py`: `resume_run`, `start_run(..., node_id=)`, `queue_execute`, the `pipeline.execute`
  job with an in-memory `RunStore`. `run_pipeline` now starts from the nodes already `completed` on the run row.

Acceptance: `tests/integration/test_pipeline_resume.py` (new) and the pipeline, chunk, project and job integration
files pass; `make check` green.

Deviations and decisions:
- **Total cost of a resumed run** includes what earlier attempts spent on nodes that were run again or dropped
  (kept in `pipeline_runs.input.earlier_cost_usd`), so it can exceed the sum over `node_states`. A failed or
  interrupted node may have paid, so after resuming one the total stays null even when the retry succeeds.
- **Nothing is reused** if a selected document is no longer ready or the chunk ids changed. This is checked when the
  resume is queued and again when its job starts. A resume keeps the run's document selection: documents added
  since are left out.
- **A `node` run never changes the pipeline's status**: it says nothing of the whole graph. A resume of a `full` run
  of an older version does not change it either.
- Only the job named on the run row may write or settle it (`run.job_id`, besides the lease).
- A resumed run clears `error`, `output`, `started_at` and `completed_at`; `started_at` is that of the latest attempt.
- A resume of a run that is pending, running or completed is 409 `run_not_resumable`; of two resumes at once the
  loser gets that or 409 `index_busy`.
  A resume sent after the run ended but before its job did is also 409 `index_busy`.
- A single step needs the whole graph to be valid, and a `query` only if it runs a retriever, reranker or generator.
- `/pipeline/execute` results hold completed nodes, errors hold failed ones; a skipped node is in neither.
  `project_id` missing is 400 `invalid_pipeline` (`project_required`). Its job payload holds the query and graph,
  which `GET /jobs` shows to the owner.
- `pipeline_store.delete` locks the run rows before the pipeline row, the order a resume takes them in.

Not verified: the whole `make test-int` (left to the orchestrator); any real paid provider (stubs only); the
delete-versus-resume lock order under load.

Follow-ups:
- A single step on the chunker that re-chunks leaves those chunks without vectors until an embedder node runs.
- There is no "cancel" or "resume" for `pipeline.execute` beyond `POST /jobs/{id}/cancel`.

## P37 — Benchmarks and datasets UI — DONE

Features: X-BEN-01, X-BEN-02, X-BEN-03, X-BEN-04. No migration, no new dependency; API contract regenerated.

- **API:** `GET /bench/report` (public) serves every committed result: sweeps, in-sample and held-out calibrations,
  the held-out comparison, contextual A/B and backend parity. `bench/committed.py` is pure; a file that does not fit
  is named in `unreadable` and the rest is served.
- **`/benchmarks`:** committed results, and for signed-in users their runs (Quick and Chunkers presets, no LLM
  reranker). Sortable results table, cost and MRR@10 chart with its Pareto front (computed in `lib/bench.ts`, exact
  ties kept, unknown cost left out), hit@k chart, each with its figures in words or a table and its source above it.
- **`/datasets`:** list and project filter, JSONL import, offline or model generation as a job, item review, edit and
  delete, dataset delete.

Acceptance: `make check` green (1954 backend unit tests passed, 2 deselected; 272 frontend tests in 21 files; ruff,
mypy, eslint, tsc and the contract check clean). `pnpm build` passes.
`tests/integration/test_bench_report_api.py` and `test_benchmark_runs.py`: 13 passed.
Hand run on the production build in headless Chrome (before the legend fix, which only a jsdom test covers): light and
dark at 360 and 1280 px with no page overflow; sign-in redirect, import with a bad line and with an unresolved quote,
edit, delete, offline generation, project filter, both presets, sorting, not-found. Console: expected 4xx answers and
404 prefetches of nav pages not built yet. Held-out arms, rules-revision-3 calibrations, top sweep rows and their
hit@k, and backend parity matched the committed files.

Deviations and decisions:
- **The held-out test leads the page** and says first that the recommender is not shown to beat the fixed default.
  No sentence on the page says it beats the default, in-sample ones included.
- **Committed files override the plan:** its eddb257 figures predate the rules rework.
- The hit@k chart takes the top 5 by MRR@10 (the plan's helper name said hit@5).
- The report's schemas are in `schemas/bench_report.py`, not `schemas/evaluations.py`.
- The sweep's price model adds a flat fee for any enabled reranker, offline ones (bm25) included. The page says so;
  the model and the committed results are unchanged.
- Editing an item's quotes or document drops its spans; the server finds them again for a project's dataset.
  Item writes start from a fresh read, since `items` is replaced as a whole.

Not verified: the whole `make test-int` (left to the orchestrator); a running or failed benchmark run and the job
progress bar in a browser (runs finished at once); the 409 and daily-cap messages in the UI; re-resolution of spans
after an edit in a project's dataset; model-written questions (stub only); a screen reader.

Follow-ups:
- Price only paid rerankers in the sweep's cost model, then regenerate the results in a round of its own.
- Another user's write between the fresh read and the `PATCH` is still lost (no version on a dataset).
- The nav has no link to `/datasets`; it is reached from `/benchmarks`.

## P29 — dashboard, projects list and upload zone — DONE

Features: F-UI-06, F-UI-07, F-UI-08, F-UI-09, F-UI-24. Commits: P29a templates and totals, P29b pages, a
small P29b fix, P29c upload. No migration, no new dependency; API contract regenerated in P29a.

- P29a: `services/project_templates.py`; `ProjectCreate.template` (default `blank`) stores the recommender's chunking
  row in `corpus_config`; `GET /projects/templates`; `GET /projects/stats?status=active|archived`.
- P29b: `components/dashboard/dashboard-view.tsx`, `components/projects/` (`ProjectsView`, `ProjectCard`,
  `CreateProjectDialog`, `useProjectActions`, `useRefreshProjects`), `formatRecent`.
- P29c: `lib/{upload-selection,read-entries,zip-listing}.ts`, `components/upload/` (`UploadZone`, `useUpload`,
  `UploadStatus`).

Acceptance: `test_projects.py`, `test_project_templates.py` and `test_openapi_cli.py` pass (integration on
`rtx_p28_1`); `make check` green (1941 backend unit, 303 frontend); `pnpm build` green. Checked by hand on the
production build in headless Chrome against the real API with the stub model, light and dark, 360 and 1280 px:
empty dashboard, create from a template, upload with two files refused in the browser and one by the server,
folder drop, ZIP with an entry left out, a drop beside the zone, archive, delete, a blocked stats request. No
page scrolled sideways. The console showed the 401 of the signed-out session check and 404s for pages not built yet.
The upload components are on no page yet, so they were checked on a temporary page that was not committed.

Fixed after looking: a very long project name filled its card (now three lines); "Not available" wrapped in the
recent-projects table; a zone that takes one file still offered and accepted folders.

Deviations and decisions:
- `useUpload` and `UploadStatus` are beyond the plan: progress, cancel, retry and per-file errors need an owner.
  `UploadZone.onSubmit` returns nothing and the selection clears on submit; `retry` resends it.
- A new pick replaces the earlier one. `multiple`, `folders` and `zip` default to true; `zip={false}` refuses archives.
- A folder drop leaves out what the server leaves out of a ZIP (also `node_modules`, `__pycache__`, `.git`, `.pyc`),
  not only the four names of the plan. A ZIP's listing omits what the server would skip and shows the count.
- The dashboard's "Create a project" opens the dialog instead of linking; recent projects are a table.
- `ProjectCard` takes `now`. `CreateProjectDialog`'s `onCreated` replaces the default move to the project.
- No frozen file changed; `lib/api/types.ts` was appended to.

Not verified: the whole `make test-int` (left to the orchestrator); a screen reader; browsers other than Chrome;
a folder chosen with the folder picker or dragged by a person (the drop was driven over DevTools); cancel of a
large upload in a real browser (unit tests only); "Load more" past 24 projects in a real browser.

Follow-ups:
- `/projects/{id}` is built in P30: until then opening or creating a project lands on "not found".
- Mount `UploadZone`, `useUpload` and `UploadStatus` on the pages of P30, P31 and P35.

## P26 — presets — DONE

Features: F-PRE-01, F-PRE-02, F-PRE-03, F-PRE-04, F-PRE-05. Migration 0010 (revises 0009), no new dependency;
API contract regenerated. New setting `RETRIVEX_SEED_PRESETS` (default true); new command `retrivex seed-presets`.
Routes (signed in): `GET /presets` (`category`, `page`, `per_page`), `GET /presets/{id}`,
`POST /presets/{id}/apply` (201); admin only: `POST /presets/initialize`, `PATCH /presets/{id}`.
`{id}` is a UUID or `default` (General Purpose QA).

- `presets/builtin/*.json`: ten presets (qa 3, search 2, analysis 3, chatbot 2), each with its configuration,
  recommended hosted models, limitations and the spec's metrics marked `measured: false`.
- `presets/service.py`: upsert by `builtin_key` at startup, on the command and on `initialize`; visibility, admin
  edit and apply. `presets/graph.py` turns a configuration into the usual linear graph.
- `pipelines.preset_id` is now a foreign key (`ON DELETE SET NULL`); 0010 first nulls ids that name no preset.

Acceptance: `tests/unit/test_presets.py` and `tests/integration/test_presets_api.py` (new; every preset runs on the
sample corpus, offline, to `completed` with a non-empty answer) and the pipeline, project, retrieval and CLI
integration files pass; `retrivex seed-presets` twice on a fresh database gave 10 inserted, then 10 unchanged;
`make check` green.

Deviations and decisions:
- A newer file replaces a row only if its `version` is higher and no admin changed the row (`edited`). An older
  process never downgrades it, and `is_public` is never taken from the file on update.
- Startup gives seeding 15 s; a database error, a missing table or a timeout is logged (error type only) and the API
  starts. The command exits 1 on a database error or a preset file that does not load.
- An override or admin edit needs chunker, embedder, retriever and generator. An unknown technique, model id or
  parameter is 422; a known but unavailable one is saved and reported by validation, so `use_recommended` on a
  keyless server makes a draft with errors.
- `PATCH` by a non-admin is 403 whatever the id; on a visible preset that is not builtin it is 400.
- The detail adds `is_public` and `edited`. The recommended LLM is shown and never applied.
- The spec's features that do not exist (chat memory, map-reduce, score thresholds, Cohere rerank, voyage
  embeddings, HyDE with multi-query) are listed in each preset's `limitations`.
- `docs/benchmark-report.md` supports the settings as planned: hybrid scores above semantic for both embedders, and
  BM25 reranking lowers MRR for bge (it helps hybrid with the hash embedder), so no preset reranks by default.

Not verified: the whole `make test-int` (left to the orchestrator); any real paid provider or the cross-encoder
(stubs only, the `local` extra is not installed); whether the recommended models, chunk sizes of 1500 and more,
alpha 0.4/0.5/0.6, MMR or the query augmentations improve anything: the benchmark measured none of them, and the
held-out report says nothing about cross-encoders.

Follow-ups:
- Bump `version` in a preset file whenever its content changes, or existing databases keep the old row.
- There is no way to return an edited builtin to the file's content, or to create or delete user presets.

## A10 — fixes: pipelines and presets (review A10) — DONE

All nine findings. Migration `0011`; no new dependency.

- **Graph sizes (1).** Compact JSON as JSONB prints it: 8 KB for `filters.metadata` and for `parameters`, 256 KB for a graph (nodes, edges, settings), 2,000 characters for `description`, checked in `pipeline/limits.py` before anything else walks the value, on every route that takes a graph or a part of one. Unstorable values are looked for once, at the top level, and never on output. A graph already stored above the limits can be read, renamed, replaced and deleted; saving or running it as it is gives a 422 naming the field and the limit. All ten builtin presets pass.
- **Findings reports (2).** At most `MAX_LISTED_ERRORS` findings plus one `findings_left_out`; `parse_graph` runs in the worker thread. Pydantic still builds every error first; the size caps bound that.
- **Embedding model (3).** A pipeline run and a chunk run store the new model only when every chunk of the project has a vector of it; the chunking config is still stored when the chunks change. `/query` answers `degraded` with a count when it used vectors and some chunks (of the listed documents, if the query lists any) have none of its model.
- **Listed documents (4).** In `documents` mode the chunker node also gives the listed documents' chunks vectors of the project's model when that is not the run's (output `project_model`); the call estimate and `replaces_project_chunks` say so. An unusable project model fails the node before any chunk is replaced.
- **Listings (5).** `node_count` comes from `jsonb_array_length`; pipeline and version lists load no graph. `GET /jobs` returns `result: null` and only the scalar `payload` values of at most 1 KB (`project_id` among them); `GET /jobs/{id}` is unchanged.
- **Stored text (6).** A completed run drops its checkpoints (only a resume reads them). Deleting a project empties the checkpoints, node outputs, answer texts and citations of its runs, and the `result` of its `pipeline.execute` jobs. 0011 does the same for existing rows.
- **Fallbacks (7).** Each answer has `notes` and is `partial` when a node upstream fell back; the run output has `status` and `notes`. The run's `status` column stays `completed`. Outputs stored before this read as `ok`.
- **Dates (8).** `date_after` / `date_before` take ISO dates and date-times only; a bare day as `date_before` covers that day; a date-time with a zone is compared in UTC. Both search backends share `retrieval.base.date_bound`. A graph stored earlier with a free-text date can still be read; saving or running it is refused.
- **Indexes (9).** `pipeline_version_id` of `pipeline_runs` and `execution_logs`.

Why the model switch is safe (3). The project row changes only after the last vector, under the job's lease and a lock on the row. A crash, cancel, provider failure or daily cap before that leaves the old model; a retry or resume embeds only what is missing and then switches. When the chunking and the model change together and the run stops, the re-chunked documents have no vector of the old model: the old model is kept all the same, keyword search still finds them, and `/query` says `degraded`. Only the chunker's own embedder switches, only in `project` mode. A project indexed for the first time whose run stops halfway keeps the model it had, so vector search finds nothing until the run is repeated, and says why.

Acceptance: `make check` green (2032 backend unit, 325 frontend tests); `pnpm build`. The pipeline, preset, chunk, query, job, project, evaluation, budget and migration integration files over three databases: 484 tests, one of which asserted the old checkpoint behaviour and passed after the change below. The new tests of each finding failed on the old code first (`test_graph_limits.py` unit and integration, `test_index_safety.py`, a date case in `retrieval_contract.py`, an estimate in `test_pipeline_calls.py`).

Before and after, the reviewer's reproductions on this machine (request time / longest event-loop stall):
- 3.9 MB of `[{}]` in a filter, `POST /pipelines`: 201 in 12.5 s / 7.0 s, peak memory 619 MB; now 422 in 0.14 s / 0.07 s.
- One node with 700,000 unknown keys, validate: 200 in 7.3 s / 5.0 s, 83.2 MB answer, 1,646 MB; now 422 in 0.50 s / 0.47 s, under 400 MB for the whole script.
- `GET /jobs`, 10 jobs of 7 MB: 70.0 MB; now under 0.1 MB. `GET /pipelines`, 10 stored graphs of 7.6 MB: 2.1 s; now 0.09 s.

Changed expectations in existing tests: in `test_a_run_reports_every_node_and_leaks_no_checkpoint` the stored checkpoints of the completed run are now `{}`; its checkpoint checks run on a copy read before the run ends.

Not verified: no real provider (paid calls of the new embedding step only as an estimate); no browser; migration 0011 only on test databases; `make test-int` as a whole not run.

Follow-ups:
- UI (P34 to P36): show answer `partial` and `notes`; a `null` job `result` in the list; the new 422s. During a chunk run that changes the model, `GET /chunk-status` without `embedding_model` reports the old model: pass the new one.
- `/pipeline/execute` results have no run-level `notes`; a fallback shows on the node output.
- Other job results that may quote documents (self-test, AI analysis, evaluations) are not cleared when a project is deleted.
- Dates stored in chunk metadata are still compared as text; a zone in them is not converted.
- The `file_type` and metadata filters are not applied to the count behind the `degraded` note.

## P27 — code export — DONE

Features: F-EXP-01, F-EXP-02, F-EXP-03, F-EXP-04, F-EXP-05. No migration, no new dependency (jinja2 was already
direct); API contract regenerated. Routes (signed in, the caller's pipeline only, else 404):
`POST /pipelines/{id}/export` → `{files: {path: content}}`, `.../export.zip` (`rag-pipeline.zip`, the same bytes
every time), `.../export/docker` (`Dockerfile`, `compose.yaml`, `.env.example`).

- `export/generator.py`: `flatten` (one path of the graph → `ExportConfig`), `generate`, `to_zip`. Every pipeline
  value goes to `pipeline.json`; the templates get server constants only, so user text cannot become code or YAML.
- `export/vendor.py`: the chunking, retrieval, rerank, answer and provider code as `ragcore/`, whole modules with
  imports renamed or slices of the modules that pull in the server; the import closure is checked on every build.
- Generated app: `app.py` (Typer `ingest`/`query`/`serve`, FastAPI), a one-file `.npz` index, offline extractive
  answers without a key, `/ingest` off without `APP_API_KEY`, bound to 127.0.0.1, non-root image.

Acceptance: `tests/unit/test_export.py` and `tests/integration/test_export.py` (new; the exported project is run
with `retrivex` blocked from import) and `make check` green. By hand: the "General Purpose QA" preset, exported
through the ZIP route, run in a venv without `retrivex` (packages borrowed from the backend venv by a `.pth`,
because the offline uv cache could not install the pins): `ingest`, `query`, `serve` with `/health`, `/ingest` with
and without the key, `/query`; `docker compose config` exit 0.

Deviations and decisions:
- A refusal is the usual envelope: 422 `VALIDATION_ERROR` with `details: {reason: "export_unsupported", code,
  node_id}`, not a new error code.
- `retrieval/tokens.py` is vendored too (the plan's file list predates it).
- `OPENAI_API_KEY` is used for the language model only while `LLM_BASE_URL` is empty, so it is never sent to
  another server (the product does send it).
- `/query` returns `notes` besides the planned fields, and `status` `ok` | `degraded` | `no_context`.
- `top_k` of a request sets how many passages the answer is written from.
- `pipeline/validate.py` gained `structure_errors`.
- `sentence-transformers>=5,<7` is the only unpinned requirement.

Not verified: `pip install -r requirements.txt` against PyPI; `docker compose build`/`up`/`run` (no image was built);
the hosted embedders, a real language model, the local embedders and cross-encoders in the exported app (no keys,
no `local` extra); the whole `make test-int` (left to the orchestrator).

Follow-ups:
- P36: see the routes above; the dialog should say that `system_prompt` and metadata filters are exported as text.
- The exported server checks no `Host` header (DNS rebinding can reach a keyless local app) and parses files in its
  own process.

## P30a and P30b — pipeline graph helper; project page, files and chunking — DONE

Features: F-UI-10, F-UI-11, F-UI-12, F-UI-17, F-UI-19 (page states), and the graph half of F-UI-15. Commits: P30a,
a P29 fix, P30b. No migration, no new dependency, no route or schema change.

- P30a: `lib/pipeline-graph.ts` (`buildLinearGraph`, `graphFromChoices`; the only graph builder in the frontend, to
  be extended by P31, P33, P34 and P36), `lib/use-create-pipeline.ts`, `lib/features.ts` (`BUILDER_READY = false`).
  `pipeline-graph.fixtures.json` is compared with `pipeline/build.py` by a unit test and posted to `POST /pipelines`
  by an integration test.
- P30b: `/projects/[id]`; `components/project/` (`project-view`, `header`, `upload-panel`, `file-list`,
  `chunk-run-panel`, `corpus-config`, `use-project-job`), `lib/api/job-results.ts`.
- P30c mounts in `project-view.tsx`, at the comment between `ChunkRunPanel` and `CorpusConfig`; `useProjectJob`
  follows its jobs and `isAnalysisResult` guards their results.

Acceptance: `test_pipeline_graph_fixtures.py` passes (unit; integration on `rtx_p28_1`); `make check` green (2030 backend unit, 361 frontend);
`pnpm build` green. Checked by hand on the production build in headless Chrome against the real API with the stub
model, light and dark, 360 and 1280 px: upload of the sample corpus with a `.doc` refused in the browser and an
unreadable PDF failing on the server, a chunk run, a reload during a second run (9,302 chunks) that showed its
progress again, the replace confirmation, removal of a file, archive and unarchive, deletion of the project, the
not-found page. No page scrolled sideways. The console showed the 401 of the signed-out session check, 404s for
pages not built yet and the expected 404 and 422 of the missing project.

Deviations and decisions:
- Overlap is at most half the chunk size, as the API has it, not merely below the size as the plan says.
- Two backend test files are new; no backend code changed.
- The page reads the id with `useParams` inside `<Suspense>`, as the dataset page does. An id that is not a UUID is
  422 and shows an error with Retry, not "Project not found", which is kept for a 404.
- On an archived project Reprocess and Remove are disabled too. Run is disabled while files are processing.
  Reprocess asks first when the file has chunks. A failed row also has a visible Reprocess button.
- While a deletion is in progress the panels are hidden, so nothing of the project is requested.
- P29's `UploadZone` now says how many refused files are beyond the 200 rows it shows.
- No frozen file changed. `lib/api/job-results.ts` is new beside the client, as the plan names it.

Not verified: the whole `make test-int` (left to the orchestrator); a 409 in a real browser (unit test only); a
folder or ZIP upload on this page by hand; paging past 100 files by hand; keyboard-only use; a screen reader;
browsers other than Chrome; any paid provider.

Follow-ups:
- `PipelineOut` nodes have optional `config` and `position` in the contract, so P34 must map a stored pipeline to
  `PipelineGraph`.
- A run that finished while nobody was on the page leaves no result to show; only running jobs are picked up.
- The result of a run stays as it was when a file is removed afterwards, until dismissed.

## P32 — Strategy guide pages — DONE

Features: F-UI-25, F-UI-26 (UI half). Phase plan `P32.md`. No backend, schema, contract or dependency change, and no frozen file.

- **`/guide`:** public; tabs for chunking, retrieval and reranking with counts, search and four filters, comparison of up to 3 (across tabs). `?category=` picks the tab, `?category=&strategy=` opens the drawer.
- **For P34:** `components/guide/strategy-drawer.tsx`, `StrategyDrawer({strategy, onClose, onSelect})`; `strategy.id` is any registry id or alias of the category; it needs only the query client. `lib/guide.ts` has `StrategyRef`, the labels and `DEFAULT_STRATEGY` (what a node with no method opens). `onSelect` is a paired strategy: pass it back as `strategy`.

Acceptance: `make check` and `pnpm build`. By hand on the production build (web 3132, API 8132, database `rtx_p37_1`) in headless Chrome, signed out and signed in: each tab, filters combined and the empty result, 3 compared and a refused 4th, the table and its scrolling by keyboard at 360 px, the drawer by keyboard (focus kept inside, Escape, focus back on the card), a paired strategy with Back and Forward, Copy, shared links with ids and aliases, unknown ids and categories, leaving with the drawer open, a slow network, a blocked API with Retry, light and dark at 360 and 1280 px. The only call that answers 401 is the navigation's `/auth/me`, which does not redirect.

Deviations and decisions:
- **History:** opening or switching the drawer adds an entry; closing goes back past all of them, so Back after closing does not reopen it. A shared link has nothing to go back to: closing rewrites it to `?category=`. Changing tab replaces the entry.
- The tab behind the drawer does not change when a paired strategy is in another category, so the card that opened it can take the focus back.
- A `strategy` without a valid `category` is ignored: an id alone does not name a strategy. An id with other characters than letters, digits, `_` and `-` is "not in the guide" without a request (`..` in a path would reach another route).
- The drawer also shows the entry's `guidance`; the page says that the ratings are advice, not measurements.
- The plan assumed an app that was still a scaffold (section 2); the code on main was used. `Strategy` was already in `types.ts`.

Not verified: a screen reader; Firefox and Safari (the table's keyboard scrolling relies on the browser making a scroll box focusable); a real touch device. "Copy failed" only in the unit test.

Follow-ups:
- `Tabs` with a count has the accessible name "Chunking8", without a space.
- Unrelated to this page: with no `local` extra, the default reranker (`cross_encoder`) is listed as unavailable.

## P33 — Chunk visualizer (text mode) and live preview — DONE

Features: F-UI-27, F-UI-28, F-UI-30, F-UI-31, F-UI-32. Phase plan `P33.md`. No backend, schema, contract or dependency change, and no frozen file.

- **`/visualizer`:** a document's extracted text with its chunks in colour, overlaps drawn once and striped, a chunk detail panel, all nine chunkers from the vocabulary, stored chunks or a preview, a project run for a document over 200,000 characters, and a "Typed text" tab with the live preview. `?documentId=&method=&size=&overlap=&autorun=1` is validated; a bad value is ignored with a notice.
- **For P31:** `visualizerUrl` and `parseVisualizerParams` in `lib/chunk-config.ts`; `VISUALIZER_READY` is now in `lib/features.ts`.
- **For P34:** `ChunkConfigPanel`, `chunkers`, `configFor`, `validateChunkConfig`, `needsModel`, and `useLatestRequest` (only the newest request's answer is kept).
- **For P35:** `LivePreview({config, onApply?})`, independent of the page; `TextChunkView` and `CodePointText`.

Acceptance: `make check` (backend 2076 passed, 2 deselected; frontend 437 tests in 40 files, 438 with a 409 test added after it) and `pnpm build`. By hand on the production build (web 3133, API 8133, database `rtx_p25_1`, stub model) in headless Chrome: the sample document through all 9 methods; emoji, combining characters and CRLF (every drawn chunk equals the answer's text); 230,000 characters in a project (confirm, job, all pages, parts) and without one (Run disabled); a failed document; an unknown id; bad URL values; quick setting changes on a slowed network; an offline preview and Retry; keyboard-only selection of overlapping chunks; autorun once, also after leaving and returning; light and dark at 360 and 1280 px; the "Build pipeline" body accepted by `POST /pipelines` with and without a project. The console shows only the provoked 401, 404 and offline errors, and 404s for the prefetch of `/analyze` and `/pipelines`, which are not built yet.

Timing, 199,990 characters, median of 3 runs on a busy machine (load about 5), click to painted / response to painted: recursive 512/50 (707 chunks) 130 / 71 ms; fixed 64/16 (4,167 chunks) 153 / 60 ms; fixed 32/16 (12,499 chunks) 420 / 103 ms. Selecting by click, Next or arrow key: about 31 ms (two frames, the floor of the method); a jump to another part at most 91 ms.

Deviations and decisions (where the plan and the code differed, the code was used):
- The preview takes `document_id` (R7, A2-9), so the page does not send the document's text.
- Overlap may be at most half the size (and the window), not just less than it. The API checks the default overlap of 50 also for methods that ignore it, so the page sends `overlap: 0` for those when the size is under 100.
- Stored chunks are shown first for any document that has them, with a note when the panel's settings differ. A change of settings drops a preview and the selection.
- Past 3,000 segments or 200,000 characters only 50,000 characters are in the page at a time ("Previous part", "Next part").
- `embed_text` is left out of the metadata rows: it repeats the context and the text.
- "Build pipeline" is hidden until P34 sets `BUILDER_READY`.
- Next shows a hidden, preserved page the search params of the open page. The visualizer keeps its own, or leaving it would empty it.

Not verified: the whole `make test-int` (no backend change); "Build pipeline" by clicking on the real stack (hidden; unit test, and its body by API); a document still being processed and the 409 of a running chunk job (unit tests only); more than 100 documents in the picker; Copy by hand; a screen reader; a real touch device; Firefox and Safari; any paid provider. P31's "Continue" link is not built, so nothing links here with `autorun` yet.

Follow-ups:
- Other pages that read `useSearchParams` while preserved see the open page's params too; `/guide` and the project pages have not been checked for it.
- Stored chunks do not record `window_size`, `min_chunk_size` or `threshold_percentile`; the page says so.

## F4 fixes — review of the benchmark and dataset pages — DONE

All 12 findings (4 MEDIUM, 8 LOW) of the F4 review. No migration, no new dependency; API contract regenerated. `bench/results/` and `docs/benchmark-report.md` are untouched and no figure changed.

- **FlashRank (1).** Everywhere the benchmarks page names it, the label reads "flashrank (BM25 in this build)": `displayLabel` in `lib/bench.ts`, for display only.
- **Editor closing (2).** Escape, a click outside, Cancel and Close ask before changes are discarded. Nothing closes it while a save runs, a failed save keeps the text, and a finished save closes only the item it saved.
- **Stale copy (3).** A save reads the item first; if its content differs from the copy the editor started from, nothing is written, the typed text stays and "Load the current version" is offered. Changes to other items do not count.
- **Import limits (4).** More than 2000 items is a 400 naming the limit and the number found.
- **JSONL lines (5).** `parse_jsonl` splits on `\n` only, so U+2028, U+2029 and U+0085 inside a string no longer cut a line. A test checks that every committed golden file parses as before.
- **NUL (6).** Refused in every stored text field of an item and in a dataset's name and description (400 on import, 422 on create and update), naming the line or field. A synthesized pair with one is counted as rejected.
- **Import dialog (7).** Closing it aborts the upload and navigates nowhere; a second submit sends nothing.
- **Damaged held-out files (8).** The page says the result "could not be read" and still that the recommender is not shown to beat the fixed default.
- **Hidden charts (9).** `accessibilityLayer={false}`: no keyboard stop inside `aria-hidden`.
- **Stub mark (10).** `BenchConfigSummary.stub_llm`, decided by the server per cell from the providers that scored it (`ConfigResult.scored_by`); shown in the tables, lists and tooltip. A result file without `scored_by` is marked when its run used the stub and the configuration calls the model.
- **Cut lists (11).** `GET /datasets` takes `include_unassigned` with `project_id` (owner-checked); the run dialog asks for the chosen project's datasets. Project and dataset selectors say when they are cut.
- **Run list (12).** Refreshes every 3 s while a listed run is pending or running and the tab is shown.

Found by hand and fixed: closing the item editor left the keyboard nowhere, because the Edit button was disabled while the item was read (also so before this round).

Acceptance: `make check` green (2063 backend unit, 2 deselected; 370 frontend tests in 31 files); `pnpm build`; the integration files of the datasets, benchmark runs, benchmark report and extraction limits 52 passed. The new tests of the findings failed on the old code first (the golden-file and CRLF guards pass on both, by design). By hand on the production build (web 3431, API 8431, database `rtx_p37_1`, stub model) in headless Chrome: `/benchmarks` signed out in light and dark at 1280 and 360 px (no bare "flashrank", no horizontal page scroll, stub mark in the tooltip, 21 Tab stops with none inside hidden content); signed in: an import submitted twice (one request), Escape, a click outside, Cancel and Discard with focus returned, the same and another item changed from a second tab, an import cancelled mid-upload (nothing stored), and a 36-configuration run watched in the list without selecting it from "1 of 36" to "Completed 36 of 36", after which the list was not asked again. The page's 1327 figures and labels were compared with `bench/results/` by the reviewer's script: 0 differences. Console: only the signed-out `/auth/me` 401 and the prefetch 404s of pages not built yet.

Changed expectations in existing tests: in `bench.test.tsx` the stub cell of "sorts by a head, ..." now says `stub_llm: true` (decision 10: the label no longer decides) and the `llmProvider` prop is gone there and in `hitk-chart.test.tsx`; the `cell()` fixture has `stub_llm: false`.

Not verified: a screen reader; Firefox and Safari; a real touch device. No tooltip of a `flashrank` point was reached by hovering (they lie under the `bm25` points with the same values); the unit test covers its text. `make test-int` was not run in full.

Deviations and decisions:
- An import is also refused (400) when its items would not fit the JSON body limit (8 MB) of an edit, since such a dataset could never be edited.
- A foreign `project_id` with `include_unassigned` is 404.
- A retriever that calls the model (HyDE and the like) is marked too: the stub took part in the ranking.

Follow-ups:
- A chunker that writes its context with the stub model (`contextual`) is not part of the mark.
- Browser Back or a reload still drops text typed in the item editor.

## P30c — project page: analysis, recommendation and querying — DONE

Features: F-UI-13, F-UI-14, F-UI-15, F-UI-16, F-UI-19 (loading, error and empty states of these cards). Phase plan `P30.md`, sections 4 and 6. No backend, schema, contract or dependency change. The only frozen files touched: types appended to `lib/api/types.ts`, and one fix in `lib/api/job-results.ts`.

- **Cards on `/projects/[id]`:** Analysis (rule analysis inline or as a job, AI analysis, both followed after a reload), Content profile with history, Recommendation (diagram from `choices`, stages, measurement, estimates, why-not), AI selection, Ask the documents (every registry strategy, rewrite, reranker, file filter, results, trace).
- **Fix:** `isAnalysisResult` rejected the real result of a `project.analyze` job, which has `pipeline_recommendation`, not `recommendation`. Separate commit.
- **For P31:** `useCreatePipeline` is now used by a page; `components/project/facts.tsx` (`Facts`, `when`, `labelOf`) and `refusal.tsx` (`Refusal`, for a refused request with its wait and request ID) are not tied to the project page.
- **For P34:** `lib/query-options.ts`: `strategyOptions(vocabulary)`, `augmentationOptions`, `rerankOptions(methods)`, `AUGMENTED` (strategies that take no further rewrite), for node settings. `BUILD_PLAN`: set `BUILDER_READY` to true to show "Build this pipeline".
- **For P35:** `components/project/trace-table.tsx`, `TraceTable({trace, label})`; `QueryResults({answer})`; `buildQuery(form)`.
- **For P36:** the same `TraceTable` and `lib/query-options.ts`; `QueryResults` for one side of a comparison. It labels its region "Query results": give it a `label` prop before showing two.

Acceptance: `make check`, `pnpm build`. By hand on the production build (web 3131, API 8131, database `rtx_p28_1`, stub model, worker run as a separate process so that jobs stayed queued) in headless Chrome: the 9 sample files uploaded and chunked; analysis as a job and AI analysis, each reloaded while queued; an inline analysis of 2 files; why-not and history opened; 9 strategies, a HyDE rewrite, rerankers BM25, LLM pointwise, LLM listwise, lost in the middle, cascade and diversity, a file filter; blank, over-long and 1989-character questions; typed question and results kept over a finished analysis; an archived project (queried, runs disabled); the query form by keyboard; light and dark at 360 and 1280 px with no sideways scroll. Console: only the signed-out `/auth/me` 401 and 404 prefetches of pages not built yet.

Deviations and decisions:
- **Diagram order** is Chunking, then Embedding (the order things run in), not the spec's embedding last.
- **Confidence** is the API's `per_stage` (the primary choice) and each technique's own value, not the mean over techniques. It is labelled as rule strength, not accuracy.
- **Percentages and bands only for `scores.vector`.** Other scores are a plain number with a bar relative to the best shown. Where a reranker scored only some chunks, the rest say "Not scored by the reranker".
- **With a reranker** the query retrieves max(20, K) chunks and keeps K, as the pipeline test does; lost in the middle only reorders, so it gets K.
- **"retrivex" as a provider** of a rerank step is a built-in method, not the offline embedder: it has no badge there.
- The wording of the blocked reasons differs from the chunk panel's, so each card says what it blocks.
- **Plan differs from code:** `P30.md` says a later rule analysis drops `ai_selection`; the code keeps it with its corpus fingerprint. The card says it is outdated when the fingerprints differ.
- Component tests got partial vocabularies from the shared fixture: it now has strategies, enums, `llm` and rerank methods. No existing test changed.

Not verified: a real model; a screen reader; Firefox and Safari; a real touch device. Only in unit tests: 409 and 429, the second question aborting the first, a degraded answer, a fallback profile, the benchmark measurement (the hand-run corpora matched no measured group) and "Build this pipeline" (hidden until P34).

Follow-ups:
- `GET /projects/{id}/sample-queries` exists and is not offered in the query form.
- The analyze route starts a second job while one runs (no 409). The page disables its buttons; another tab can still do it.

## P34 — pipelines list and the builder canvas — DONE

Features: F-UI-33, 36, 37, 38, 39, 40, 41, 42. Phase plan `P34.md`, in two commits (P34a logic and list, P34b canvas). The only backend file is the fixture test; no contract or dependency change. No frozen file changed (two types appended to `lib/api/types.ts`).

- **`/pipelines`:** name, project, status, node count, updated; New pipeline (empty graph, `useCreatePipeline`); delete with confirmation.
- **`/pipelines/[id]`:** palette, React Flow canvas, side panel with the selected node's connections, rename, undo, redo, clear, technique lists, the guide drawer. `BUILDER_READY` is true, so "Build this pipeline" now shows.
- **State:** one zustand store per builder (`components/builder/store.ts`), keyed by pipeline id; nothing at module level or in browser storage. `dirty` compares with the saved graph. `graph-adapter.ts` is the only file that knows both shapes.
- **Rules:** `lib/connection-rules.ts` against `GET /pipelines/rules`; `backend/tests/unit/test_rules_fixture.py` ties the frontend fixture to the server's table.
- **Keyboard:** React Flow gives Tab to nodes and edges, Enter or Space to select, arrows to move a selected node, Escape to deselect. Added: Enter on a palette item, connect and disconnect from the side panel, Delete or Backspace, Ctrl/Cmd+Z, Shift+Ctrl/Cmd+Z, Ctrl+Y. React Flow's own delete, selection, pan and zoom keys are off, and ours do nothing in a field.
- **For P35:** `BuilderSlots` (`components/builder/slots.ts`): `health`, `save`, `run` (toolbar), `config` (`NodeConfigProps {nodeId, type, config, onChange(patch), vocabulary}`, in the side panel), `footer` (under the builder). Fill the `SLOTS` object in `builder.tsx`. Inside a slot, `useBuilder()` gives `{store, rules, vocabulary, openGuide}`. Store actions: `markSaved(sentGraph, response)`, `syncServer`, `setRunState`, `resetRun`, `setPreview`, `setSettings`, `updateConfig`, `setNotice`; `toGraph` builds the body to send. Filling `save` replaces the "Saving is not available yet" line.
- **For P36:** the `wizard` slot and `footer`; `replaceGraph` and `mergeGraph(graph, rules)`, each one history entry.

Acceptance: `make check` (backend unit 2113 passed, frontend 487 passed, contract unchanged; 488 with the last test) and `cd frontend && pnpm build`; after it one more component test (palette drop) was added and the builder tests, types and lint rerun. By hand on the production build (web 3034, API 8034, database `rtx_p28_1`, stub model) in headless Chrome: list, New and delete; a preset pipeline and a recommendation pipeline edited and undone to the saved graph; "Build this pipeline" from the project page; refused connections by dragging (pair, self, duplicate, from the input side, on the node body) and by clicking two handles; a stored illegal edge (banner, red edge, remove, undo), also one into a source; Back and Forward between two pipelines (edits and zoom kept, nothing carried over); the guide drawer; the technique menu by keyboard without moving the node; building by keyboard only; a missing and a malformed id; light and dark at 360 and 1280 px; reduced motion (edges still). 30 nodes and 60 edges: a drag changes only the dragged node in the DOM, adds one history entry and causes no long task; a pointer move to the next frame, driver round trip included, took 34 ms median and 68 ms at the 95th percentile (51 and 71 with the CPU slowed four times). Console: only 404 prefetches of pages not built yet and the two requests for missing ids.

Deviations and decisions:
- The button that leads here says "Build this pipeline" (P30), not "Build pipeline".
- A legal graph cannot reach 60 edges with 30 nodes (one input per node); the limit is still enforced and was measured with a stored illegal graph.
- The palette disables `source` and `chunker` at their maximum, and source to generator is refused: the server's rules, not the spec's.
- The server rejects config keys it does not know, so a stored graph cannot hold one today; the adapter and every edit keep them all the same.
- Only the starred technique runs. A node without a stored primary shows the one the server would run.
- A source and a generator get a hidden handle only when a stored edge needs it, so no edge goes undrawn.
- A change made elsewhere while there are unsaved edits shows a notice and keeps the edits.
- The name and the settings are not part of undo: the plan's history list has neither. Both count for "Unsaved changes".

Not verified: a screen reader; Firefox and Safari; a real touch device; a real model; the stale notice by hand (unit test only). Palette drag and drop was driven with scripted drag events, not a real mouse. `make test-int` was not run in full.

Follow-ups:
- P35: until Save exists, unsaved edits are lost when the page is closed (the browser warns) or when Next drops the hidden route after several other pages (no warning).
- Merging with main conflicts in `lib/features.ts` (P33 added `VISUALIZER_READY` next to the changed line): keep both.

## P31 — landing page, analyze page, analysis report, save as project — DONE

Features: F-UI-04, F-UI-23 (and the loading, error and empty states of these pages). Phase plan `P31.md`. No backend, schema, contract or dependency change, and no frozen file touched.

- **`/`** works signed out without a redirect and shows neither set of actions until the account is known. "Measured results" takes every figure from `/bench/summary` and `/bench/report`, with its source; no number is written in the source.
- **`/analyze`:** files, a folder or a ZIP. One file that is not an archive goes to `/analyze` and opens the report; anything else goes to `/analyze/corpus` and shows the card. Cancel aborts the request.
- **Report:** "Continue to the visualizer" uploads the file once and opens `/visualizer` with the settings and `autorun=1`.
- **Save as project:** creates "Analysis - <date>", uploads once. A project that received no file is deleted again; a partly saved one stays, with the files listed. A save goes on if the page is left.
- **Fix (P33 follow-up):** a hidden project or dataset page took the open page's id from `useParams`, so it was rebuilt and lost what had been picked. `lib/use-own-param.ts` keeps the id it was mounted with. `/guide` showed no fault: it reads its tab from the URL, and the nav link has none.
- **For P34:** "Build pipeline" on the corpus card and the landing page's "Build" row follow `BUILDER_READY`; when it is true the row links to `/pipelines`, so that route must exist.

Acceptance: `make check` green (2112 backend unit, 2 deselected; 542 frontend tests in 49 files); `pnpm build`. By hand on the production build (web 3131, API 8131, database `rtx_p37_1`, stub model) in headless Chrome, 1280 and 360 px, light and dark: `/` signed out and in, with the committed results, with an empty results directory and with the API stopped; "Analyse a file" with a file over the limit, an empty one and a sample, then on to the visualizer; `/analyze` with one file, several, a folder, a ZIP, a ZIP with broken members, an empty file and a file over the limit; cancel during a slowed upload; save with full success (double click: one project), partial failure and a blocked upload (project removed); the page by keyboard; the hidden-page case before and after the fix. Found by hand and fixed: the focus was lost after Dismiss.

Deviations and decisions:
- **No 600/80 fallbacks.** A refused recommendation says why and offers no Continue; nothing is made up.
- **The regret sentence quotes rules revision 3** (the plan's rule: a real embedder, newest revision): in-sample 0.029 against the default's 0.044, not the plan's 0.115 against 0.044, which is revision 2. A lower in-sample figure is never worded as better: the sentence starts by saying it does not show that the recommender beats the default, and adds that held-out documents did not show it. `regretSentence` takes a third argument for that.
- The one request has one state for all its files (Pending, Uploading, Analysing); Done and Error per file come with the answer.
- With a corpus, "Build pipeline" saves first and does not go on by itself if some files were not saved.
- A batch of one file that is not an archive counts as one file.
- A report is closed when its page is left (the dialog's own rule); the corpus card is kept. A request still running is dropped, and the page then says it was cancelled, with "Analyse again".

Not verified: "Build pipeline" against a real builder (hidden until P34; unit tests cover it both ways); a ZIP or folder near the limits; a server 413 on these pages (the zone refuses first); an analysis that takes minutes; a real model; a screen reader; Firefox and Safari; a real touch device; drag and drop on `/analyze` (the zone's own tests cover it).

## Review A11 fixes — code export — DONE

The 11 findings of the code export review, all accepted, each with a test that failed on the old code first. Changes are in `export/templates/` plus one constant in `generator.py` (`uses_keywords`); no product module, vendored code, route, schema, contract or dependency changed.

1. **One bad file** fails alone, named with its error type only (id and `index.replace` included; non-UTF-8 names are escaped). What was done is saved when a later file or an interrupt ends the run. A partly failed ingest still exits 0 (README says so).
2. **Without `APP_API_KEY`** only `/health` answers a `Host` that is not `localhost`, `127.0.0.1` or `[::1]` (403). With a key there is no host check.
3. **One ingest at a time:** `flock` on `index.lock` from load to save, CLI and server; the second fails at once (HTTP 409).
4. **The index is loaded once** per file version (mtime, size, inode) and load, search and save run in a thread. The memory backend is read-only after it is built, so queries share it.
5. **Key and host are checked before the body is read;** `/query` takes 64 KB; validation errors do not repeat the input.
6. **README** says keyword ranking is BM25 here and PostgreSQL full text in Retrivex, only for retrievers that use keywords (D18 unchanged).
7. **A name twice** in one request: the first is taken, the rest are listed as skipped.
8. **An index of other settings** is refused by `ingest` too; nothing is replaced by itself. No existing test pinned the replacement.
9. **`LLM_MODEL`** wins for the reranker's model calls too.
10. **A damaged index** gives the "delete and ingest again" message; record shapes and vector dtype, shape and finiteness are checked; HTTP texts carry no path.
11. **`$` in `.env`:** single quotes keep it in both the shell and Compose (checked); said in `.env.example` and the README.

Also: an integration test that the exported app and the server's code on the memory backend give the same answer text and passages (six graphs, three questions, sample corpus).

Deviations and decisions:
- The server's side of the parity test replaces `PgSearchBackend` with the memory backend over the stored chunks, ordering equal scores by the export's chunk ids (the server's ids are random).
- **Changed test:** `tests/integration/test_export.py` now calls the exported app as `http://localhost`; its old host `app` is refused without a key.
- **With a key every path needs it** except `/health` and the API docs, so unknown paths answer 401. The check reads the path as the router does: a first version compared it literally, and `/query%0A` or a `--root-path` prefix passed without the key.
- **Without `fcntl` (Windows)** the app runs without the lock; the README says to run one ingest at a time.
- **The offline embedder pauses between batches** (`OfflineEmbedder` in `providers.py`): in a thread it still kept `/health` waiting through a whole large upload.
- A provider that is unavailable still ends the run (every later file would fail the same way); what was done is saved. Messages of the app's own extraction errors are still shown.

Measured with a 62 MB index (16 cores, other work running), before → after: one query 1.0 s → 0.07-0.16 s; five at once 1.0-5.8 s → 0.2-0.65 s, worst `/health` 5.8 s → 0.4 s; during a 5 MB upload, worst `/health` 1.4-2.4 s → 0.1 s. The first query after a change to the index still pays the load (1-2.5 s).

Acceptance: `make check`, `pnpm build`, `tests/integration/test_export.py`. By hand: "General Purpose QA" and a hybrid BM25 pipeline exported through the ZIP route and run with `retrivex` blocked (folder with a damaged PDF; queries; serve with and without a key; foreign `Host`; two ingests at once; Ctrl+C keeping the done files); `docker compose config`.

Not verified: an image build or a running container; macOS and Windows; a real model.

Follow-ups:
- The PDF library's own warnings ("Invalid MediaBox") still reach stderr during ingest.
- Reading the index's JSON holds the interpreter lock, so a much larger index would again delay other requests while it loads.

## P38a — Backend hardening: capped compute, quotas, body timeouts, public defaults — DONE

Features: X-AUTH-01, X-JOB-01, F-DOC-01, F-DOC-04, F-DOC-05, F-ANL-01, F-ANL-06, X-BEN-01.

- Texts over 200,000 characters are analysed and chunked (plain strategies) in an exec'd child with time and memory caps
  (`compute.py`, `compute_child.py`, plumbing shared with extraction in `isolation.py`). Over a limit: 422
  `analysis_limit`, or `chunking_failed` for that file only.
- Per user: storage, document and dataset limits (413 `quota_exceeded`, 409 `dataset_limit`), checked under an advisory
  lock; two uploads in flight per process (429 `too_many_uploads`); 408 `request_timeout` for an idle or slow body.
- The published demo password is refused in production; `SEED_DEMO` is off by default; a `Secure` session cookie is
  `__Host-retrivex_session`; `OPENAI_API_KEY` is not sent to a custom `LLM_BASE_URL`.
- A second project analysis while one is queued or running is 409 `ALREADY_EXISTS`, details
  `{"resource": "job", "id": <that job>}`.

Deviations and decisions:
- **Defaults differ from the plan:** analysis 300 s (not 60) and compute memory 2048 MB (not 1024). Measured in the
  thread: 100 MB of text, the accepted maximum, took 67-120 s and up to 1.5 GB.
- The child also gets `llm_model` and `contextual_max_doc_chars`, which the recommendation reads.
- `semantic` and `contextual` stay in the thread; their deadline is checked between model calls, so the base splitting
  before the first call has no time cap. With `enable_nli` the child has no memory cap and loads the model per request.
- Upload slots cover the routes that keep a file, as planned; `/analyze*` and `/datasets/import` have none.
- The dataset limit also applies to synthesis (at the request and again in the job).
- `https://api.openai.com` is not a custom base URL. A custom one that answers 401/403 while only `OPENAI_API_KEY` is
  set says to use `RETRIVEX_LLM_API_KEY`, and the API warns at startup.
- The web proxy passes on both cookie names and the API reads only its own. Sessions signed in under the old name on
  a `Secure` server have to sign in again. Frozen file `src/server/api-proxy.ts` changed in its own commit.
- Beyond the plan: the hash embedder yields between slices (vectors unchanged; it is vendored into the export), and
  chunk rows are built in a thread.
- No migration, no new dependency, no contract change. No existing test expectation changed.

Measured worst `/health` with one large request running (16 cores, other work running), before → after: `/analyze` of
5 MB p99 273 → 10 ms (max 273 → 121); profile of 499k hostile characters 136 → 8 ms; recommend 66 → 13 ms; analysis job
of 7.2 MB max 100 → 37 ms; chunk and store of a hostile 600k-character document max 851 → 312 ms (p99 16 ms); embedding
2 MB at chunk size 512 max 381 → 48 ms, at 8192 max 1102 → 34 ms.

Acceptance: every part of `make check` (2,214 backend unit, 503 frontend), the integration suite over three databases
(600 passed), `pnpm build`, `gitleaks` clean. By hand on the running API: idle body 408 at 30.0 s, dripped body 408 at
its total, an upload that keeps sending 201, a job's event stream open past every timeout, third upload 429 and both
slots back after disconnects, a full quota refused before the body is read (also through the web proxy), a hostile text
analysed, and a chunking over its limit failing alone with no child left.

Not verified: the `__Host-` cookie in a real browser; a real model or provider; NLI in the child; memory in a container
under several compute and extraction children at once; more than one API process.

Follow-ups:
- P38b: size container memory for 2 × 2048 MB of compute besides 4 × 1024 MB of extraction, or lower them in the demo
  env file; the demo needs `ALLOW_DEMO_CREDENTIALS=true` and `SEED_DEMO=true`.
- Frontend: show `analysis_limit`, `too_much_text`, `quota_exceeded`, `dataset_limit`, `too_many_uploads` and
  `request_timeout`, and on the analysis 409 follow the job in `details.id`.
- The longest stall left is while a very large number of chunks is stored.

## P35 — node settings forms, save, health check and runs — DONE

Features: F-UI-34, 43 to 51, 54, 56. Phase plan `P35.md` with its addendum, in two commits (P35a forms and save, P35b health and run) and one of fixes from the hand checks. No backend, schema, contract or dependency change, and no frozen file changed.

- **Forms** (`components/builder/config/`): one per node type. Defaults come from the vocabulary (`lib/smart-defaults.ts`), with "Recommended" or "Auto" and the reason. Pickers list registry techniques only.
- **Save:** one PATCH with nodes, edges and settings; "Saved" only on 2xx; edits made while it runs stay unsaved. Saving over a copy changed elsewhere asks first and offers to load that copy. A clean builder takes it over by itself.
- **Health:** `POST /pipelines/validate` 300 ms after a change and again after a run; popover, click selects the node, error ring, the node's findings in its panel.
- **Run:** validate with `for_run`, confirm when the project's chunks would be replaced, save, start, follow. Refused with reasons when invalid, without project or question, or while the saved copy is newer. A run under way is followed again after a reload and can be cancelled.
- **For later phases:** `NumberField` and `DefaultNote` (`config/fields.tsx`), `useSavePipeline` and `saveProblem`, `contentOf`, `withPrimary`, the store's `report`, `follow` and `showRun`, `useRunRecord`, `mapNodeStates`. `useUpload` takes an optional `onStored(ids)`.

Acceptance: `make check` green (2153 backend unit, 2 deselected; 621 frontend; contract unchanged); after the hand-check fixes lint, types, the frontend tests (622 in 62 files) and `pnpm build` again. By hand on the production build (web 3034, API 8034, database `rtx_p28_1`, stub model) in headless Chrome: empty canvas to a run with an answer; a preset; the chunk replacement confirm; a save with an edit in flight; a save with the API stopped, then retried; reload during a run and cancel (worker off); a failing node (document deleted while the run waited); two pipelines with Back and Forward and the leave toast; the main path by keyboard only; 360 and 1280 px, light and dark; "Try on text" at 360 px. Found by hand and fixed: the source form repeated its document list; health was stale after a run; the run footer was below the fold; wording of a waiting and a cancelled run.

Deviations and decisions:
- **Changed P34 test:** `builder.test.tsx` asserted "Saving is not available yet"; it now asserts the Save button.
- With a run shown the builder's columns are shorter, and the footer scrolls inside its own height on wide screens.
- Alpha is shown for hybrid only (the plan); `fetch_k` and `rrf_k` are not shown; `mmr_lambda` is added for MMR.
- A number outside its limits is not written to the node and the field says so. "Chosen documents" with none chosen is written, and saving is refused until fixed.
- A chunker method that does not read the overlap may get it set to 0, with a note.
- The live preview is in a "Try on text" dialog.
- "price not verified" is shown for paid embedding prices only.
- A change made elsewhere between the last refetch and a save is not noticed: PATCH has no version check.
- Node states are cleared on leaving the page and put back from the record. After a reload only a run still under way is shown.

Not verified: a screen reader; Firefox and Safari; a real touch device; a real model or paid price; by hand, the save-while-stale dialog, a partial result, upload and paste from the source node, and a reranker that takes a model (unit tests cover the first, second and last, and a failed upload). `make test-int` was not run; no integration file changed.

Follow-ups:
- Resume and single-node run are not offered.
- The project picker lists the first 100 projects; a source node names documents beyond the first 100 "Another document".
- `metadata_filter` reads alpha too, but the form offers it for hybrid only.
- The API's shutdown waits for open job event streams (seen with a run still queued; `--timeout-graceful-shutdown` bounds it).

## Review F2 fixes — the project pages — DONE

The 10 findings of the project pages review (4 medium, 6 low), all accepted, each with a test that failed on the old code first. No migration and no dependency. `ProjectDetail` gains `chunk_settings`, `unprocessed_files` and `analysis_documents_changed` (contract regenerated); no existing field changes meaning.

1. **"Current chunks" comes from the chunk rows** (method, base method, size, overlap, files and chunks per group), not from the saved settings. A partial run shows each group; differing saved settings are labelled "Last run asked for"; while a run is active the label says the chunks are being replaced. Where the rows do not hold every setting (`fully_recorded`), running again with the same values asks first.
2. **Unprocessed files are counted by the server** over the whole project. The run buttons, the polling and the refresh at the end use that count, not the 20 files on screen.
3. **The server says whether the documents changed** since the analysis: each analysis stores its documents' ids, `updated_at` and a hash of the text; the text is hashed again only for a row whose `updated_at` moved. An analysis stored before this reads as unknown. The count comparison is gone.
4. **Tokens** are "about" characters / 4 for stored and preview chunks; the stored word count is no longer shown.
5. **A filtered question** says how many files are really sent, names ticked files left out (removed or not ready), and does not search all files when that leaves none.
6. **Settings without a field** go along only while the method is unchanged and no recommendation was applied; non-default ones are named with "Current chunks".
7. **After a cancel or an unanswered upload** the page says files may be stored and refreshes the list; Retry asks the project first and leaves out files it has with the same name and size (also inside a partly stored ZIP), and says how many. No server change.
8. **The running job is looked up by kind,** all pages; a failed lookup is shown with Retry and the run buttons stay disabled.
9. **The time of a project run** is the job's `started_at` to `finished_at`; without them none is shown.
10. **Focus** moves to the next file's or card's actions button, else to the section or page heading; after an inline Reprocess it stays in the row.

Also: the project detail no longer loads the documents' extracted text on every request.

Deviations and decisions:
- **Changed test assertion:** `visualizer.test.tsx` "shows stored chunks and says how they differ from the panel" expected `3`, the stored word count shown as tokens, which is finding 4. It now expects "about 2" and no `3`.
- `use-upload.test.tsx` now answers the project request that Retry makes; its assertions are unchanged.
- The rows record size, overlap, method and base method only, so no `config_hash` was added: other methods ask before a run instead.
- `PageHeader` gains an optional `titleRef`; `useFocusAfterRemoval` is shared by the file list and the project cards. No frozen file changed.

Measured: 130 files with 5,289 chunks, project detail median 26 ms (max 31 ms, 28 KB) before an analysis and 33 ms (max 52 ms, 52 KB) after one, 20 requests each.

Acceptance: `make check` (2,152 backend and 571 frontend tests), `pnpm build`, integration `test_project_detail`, `test_projects`, `test_analyze_api`, `test_recommend_api`, `test_ai_analyze` (49 passed). By hand, production build in headless Chrome, 360 and 1280 px, light and dark: a cancelled chunk run (two groups shown), three unprocessed files beyond the first page (buttons disabled, enabled again by polling), a file swapped after an analysis (said outdated), focus after removing a file and after archiving and deleting a card (keyboard), a run from the visualizer ("in 1.6 s"). No horizontal overflow. The console showed only the 401 before sign-in and prefetch 404s of `/pipelines`, a link in the navigation whose page is not built yet.

Not verified: findings 4-8 in a real browser (component tests only); a screen reader; browsers other than Chrome; a real model; the chunk label during a pipeline run.

Follow-ups:
- A pipeline run already going when the page opens is not noticed by the chunking panel until a run is refused with 409.
- The profile and recommendation cards are not marked when the documents changed; only the analysis card says so.
- Other places lose the focus the same way (by reading, not run): the Dismiss buttons, "Use recommended settings", "Search all files", "Show stored chunks", "Load more".
- `bench/my-runs.tsx` takes the first 100 projects without saying the list is cut.
- Retry while the server is still storing the cancelled upload could store a file twice.
- With a 409 for a second analysis (P38a), the rules run should follow the running job as the AI run does.
- `components/builder` and `app/pipelines` were not on this base, so they were not checked; `app/analyze` was, with nothing to report.

## Review B4 fixes — backend hardening — DONE

Features: X-AUTH-01, X-JOB-01, X-BEN-01, F-DOC-04, F-DOC-05, F-DOC-08, F-ANL-01, F-CHK-01.

The eight findings of the review of P38a.

1. **Connections:** suggest profile, recommend and explain, rerank, the three evaluate routes, similar chunks, pipeline
   test, chunk judge, `run_query` (query, evaluation runs, pipeline nodes) and the document download close or commit
   their session before they wait for a slot, a model or a slow client. Chunking preview, the analyze routes, the job
   event stream and register/login already did.
2. **Quota lock:** datasets have their own lock. An upload writes its files with no lock and no connection, then admits
   them in one short transaction; a batch far over the limit stops writing early. A lock wait is at most 5 s (429
   `busy` with `Retry-After`).
3. **Compute pool:** one child per user; a request waits `RETRIVEX_COMPUTE_WAIT_SECONDS` (30), then 429 `busy`; a job
   waits as long as it must. `/analyze*` uploads take an upload slot. Analysis, profile and recommend work for a client
   that has gone is cancelled and its child killed.
4. **Extracted text** is checked against the storage limit under the quota lock; over it the document fails with a
   message and stores no text.
5. **Slow uploads:** the body limit is 3600 s, as the web server's. The proxy's "interrupted" message names time.
6. **Synthesis:** queued and running syntheses count towards the dataset limit, and the job checks before its calls.
7. A failed cancel check is logged and made again.
8. **Chunk answers** send each metadata string once, under a 256 MB limit of their own; chunks are unchanged.

Deviations and decisions:
- **Lock order**, written in `services/quota.py`: quota lock, job lease, document rows, project row. That is what the
  code does; the fix plan named the project row second. Deleting a project is the exception.
- Jobs wait 60 s for a quota lock, requests 5 s: a job's text is extracted or its questions are paid for by then.
- New text counts by its UTF-8 length before it is stored, which is at least what PostgreSQL will use.
- One user's analyses can now make their own profile, or their own request during their own chunk job, answer 429.
- A client that has gone is logged as status 499.
- **Changed tests:** `test_body_limit` used `/api/v1/analyze` as the upload that takes no slot (now
  `/api/v1/datasets/import`); the fake child in `test_compute` answers in the new chunk format.
- No migration, no new dependency, no contract change. New reasons only: `busy`, and `too_many_uploads` on `/analyze*`.
  Frozen file `src/server/api-proxy.ts` changed in its own commit.

Tests were run on the old code first and failed, except: an unexpected upload error leaving nothing, the three rounds of
upload, reprocess, analysis and deletion at once, reprocessing not counting the old text, and the proxy passing on a
408 (all held before). The turn tests failed there only because the functions did not exist.

Measured with one user sending four 32 MB corpus analyses, a ZIP of 1,000 files, 20 datasets and 30 profiles, another
user's `/auth/me` every 0.25 s (16 cores, other work running), before → after: median 15.5 s → 10 ms, worst 30.3 s →
125 ms, 25 answers of 500 → none. After the fix the same order gives the ZIP `too_many_uploads` and the profiles
`busy`, because the analyses hold that user's upload slots and child; with the ZIP sent first it is stored and the
worst `/auth/me` is 58 ms. Chunk answer for 5M characters under six levels of long headings: 111 → 24 MB; the largest
ordinary one found, 38 MB.

Acceptance: `make check` (2,235 backend unit, 656 frontend), `pnpm build`, `gitleaks` clean; the integration files
touched by the change, not the whole suite. By hand on the running API: the load above, and an analysis abandoned after
8 s left no child process.

Not verified: the whole integration suite; the new messages in a browser; a real model; more than one API process.

Follow-ups:
- Requests still wait for an extraction slot without a limit, and one user can hold several of those.
- A job waiting for its owner's turn holds a worker slot.
- Deleting a project locks its row and then its documents, so it can deadlock with work on those documents.
- A refusal sent before a large body is read can reach a client that is still sending as a connection reset.
- Frontend: show `busy` and `too_many_uploads` on the analyze page.

## P38b — Docker images, compose stack, demo seed, smoke test — DONE

Features: X-DEMO-01.

- `retrivex migrate` and `retrivex seed-demo [--reset]`; the seed (project, nine documents, chunks, questions, an
  evaluation, a benchmark, a pipeline) runs its own jobs on the offline models, whatever providers are configured.
- `make demo`: `compose.yaml` now runs db, a one-shot `migrate` step, API, worker, web and Caddy (the only published
  port, `127.0.0.1:3000`). `scripts/demo-env.sh` writes `.env.demo` once with random secrets. `make e2e` runs
  `scripts/smoke-stack.sh`: a fresh stack as `retrivex-smoke` on 3100, nine Playwright tests, then `down -v`.
- One new dev dependency, `@playwright/test` 1.62.1 (the version whose Chromium was already installed). Frozen file
  changed, as planned: `frontend/next.config.ts` (`output: "standalone"`).

Deviations and decisions:
- **No internal `data` network:** API, worker and migrate join the default network, where `db` already is, so that the
  `db` service and its network stay as they were (`make db-up` does not recreate the container: same config hash).
  Web and proxy cannot reach the database; the database container is not cut off from outbound traffic.
- **Lower child caps in the stack** than P38a's defaults: extraction 2 x 512 MB, compute 1 x 1024 MB (server-wide
  settings still win). Container limits: API 3 GB, worker 3 GB, web 1.5 GB, proxy 256 MB. API and worker: parent about
  0.5 GB + 2 x (0.15 + 0.5) + 1 x (0.15 + 1) GB = about 3 GB, each process counting its own slots.
- **HTTP/1.1 only:** the demo is plain HTTP on loopback and browsers use HTTP/2 only with TLS. `deploy/Caddyfile` says
  how to serve a host name with TLS; nothing was bought or registered.
- `pnpm start` is unchanged and still serves; Next warns that it is not how to run a standalone build.

Measured in the containers (16 cores, other work running):
- Memory: five 19.5 MB text files to `/analyze/corpus` end in 422 `analysis_limit` after 55 s; two such requests at
  once likewise. API peak 1,861 MB of 3 GB, no kill, no restart, a small analysis works afterwards.
- Web while 495 MB passes through in one batch: 46 MB at start, about 0.6 GB after one, 1.1 GB after two at once. Seven
  single uploads in a row stayed at 0.6 GB. The memory is kept (`MALLOC_ARENA_MAX=2` changed nothing). At a 1 GB limit
  it hit the limit and swapped, hence 1.5 GB.
- Absolute-form request: 400 from Caddy. Twenty-one failed sign-ins, each with another forged `X-Forwarded-For`: 429;
  at the same moment another source address got 401.
- `docker compose stop api` with a job's event stream open: the stream ends after 20.3 s, the command after 20.9 s
  (grace 30 s), and the job, which runs in the worker, completes. A worker stopped in the middle of a chunking job takes
  it up again 63 s after it starts (second attempt) and completes it.

Acceptance: `make check` (2,215 backend unit, 654 frontend, contract unchanged); the six integration files touched or
close to the change (51 passed), not the whole suite; `pnpm build`; `docker compose config -q`; `make demo` from no
volumes leaves a clean tree; `make e2e` from no volumes, 9 of 9 passed.

At the merge with P36: the proxy's limit for a request body is 1 h, as the web server's own (it was 10 minutes), and
the smoke test looks for the field "Question" by its exact name, as P36 added a "Question tester".

Not verified: TLS, a real host name or a second proxy in front; arm64; a real model or provider; the worker's memory
under its own worst case (two extractions and one compute child at once); more than one API or worker process; the
stack on macOS or Windows.

Follow-ups:
- Web proxy (`src/server/api-proxy.ts`): when the API refuses an upload before reading it, the web server sometimes
  answers 502 "The upload was interrupted" instead of the API's answer (seen once for a third simultaneous upload).
- Web: find why a batch upload's memory is kept, before the storage or upload limits are raised or many users share it.
- The worker does not handle SIGTERM: a job it was running waits for the heartbeat to expire before it starts again,
  and evaluation and benchmark jobs, which have one attempt, fail.
- A later phase can reuse `services/demo_seed.py` (`seed_demo`), `services/project_removal.py`, `scripts/demo-env.sh`,
  `scripts/smoke-stack.sh` and `frontend/e2e/smoke.spec.ts`.

## P36 — UI: wizard, recommendation loader, question tester, code export, cost — DONE

Features: F-UI-35, F-UI-52, F-UI-53, F-UI-55, F-UI-57.

- **Wizard** (four steps, summary, Apply; Merge or Replace on a filled canvas, each one undo entry, the name included) and the **recommendation loader** for a project's stored analysis. A technique that cannot run or cannot be shown on the canvas is listed as "Not applied".
- **Question tester** below the canvas: sample questions, answer with its passages, judge, score range, stage trace, "Run again", and the project retrieval check.
- **Code export:** file list, viewer, copy, ZIP; the server's refusal with "Show the node".
- **Cost chip and popover** from the health check's own request, with queries per month.
- Two gaps from P35's review: a Retry after an unanswered upload keeps the project's own files ticked on the Source node; a graph changed between a run's check and its start is checked again.

Deviations and decisions:
- `POST /recommend` returns no `choices`, so `lib/recommendation-graph.ts` mirrors the server's `choices_from`; `test_recommendation_graph_fixtures.py` holds the shared fixtures to the server. The contextual-retrieval augmentation is not applied to the chunker and is listed instead.
- The cost popover does not call `/cost/estimate-*`: the query estimate charges a flat amount for any reranker, offline ones too, and the ingestion estimate takes no chunking method. Backend addition: the validation's `estimated_cost` gains `per_query_breakdown` and `ingestion_breakdown` (contract regenerated).
- **Changed test assertion:** `test_pipeline_validate.py` `test_cost_is_the_estimate_of_the_flat_graph` compares the whole estimate, so it now lists the two new fields.
- The trace uses the existing `TraceTable`; no `trace-timeline.tsx`.
- The tester sends only each node's primary technique and no system prompt (said on screen). "These answers use the previous chunks" comes from the server's `replaces_project_chunks` warning.
- `lib/api/job-results.ts` gains `ValidationRunResult`; `lib/api/types.ts` gains two types. No other frozen file changed.

Acceptance: `make check`, `pnpm build`, integration `test_pipelines_crud`, `test_export`, `test_pipeline_runs`, `test_pipeline_graph_fixtures` (55 passed). Vitest covers the request body's type and that Apply makes 7 nodes.

By hand, production build, offline stub model, headless Chrome, 1280 and 360 px, light and dark: wizard to graph, saved and run; loader on an empty and a filled canvas (Merge, one undo, Escape); tester before any chunks and after, answer, judge, trace, retrieval check; export viewed, ZIP downloaded (70 entries, as many as listed), "Save and export", a refusal with "Show the node"; cost at 1,000 and 20,000 queries a month; API stopped, then Retry; wizard, Apply and a question by keyboard. Found and fixed there: a run that ended before the page saw it running left the project data stale; the export's file list hid the viewer and buttons; sample questions did not wrap at 360 px; focus was lost after a sample question; the builder's height did not allow for two toolbar rows.

Not verified: a screen reader; browsers other than Chrome; a real model; a real clipboard (the write was stubbed); running the downloaded app; by hand, "Replace", a save conflict during export, a partial answer and the daily cap; the two P35 gaps (component tests only).

Follow-ups:
- `POST /recommend` could return `choices`, which removes the mirrored mapping.
- `/cost/estimate-query` should not charge for offline rerankers.
- The chip reads "$0.00 per query" for an all-offline pipeline while the wizard shows the recommender's estimate for a priced model.
- Other places still say "Stub LLM" where the tester says "Offline stub model".
- `Button` keeps one line whatever class is passed (`cn` does not merge); long labels need an inner span.
- "Show the node" selects the node, but focus returns to "Export code".

## Review F3a fixes — the pipeline builder's core — DONE

The 12 accepted findings of the builder core review. Each got a test that failed on the old code first: 3 integration tests, and 40 frontend tests of which 39 failed on the old sources (the other pins what must not change). No migration and no dependency; contract regenerated; no other frozen file changed.

1. **A save names the version it holds.** `PipelineUpdate` and `PipelineRunRequest` take an optional `expected_version`, compared under the row lock; a mismatch is 409 `version_changed` with `current_version`, and nothing is saved or started. The builder sends the version it last loaded or saved, reads the pipeline again on 409 and keeps the edits. "Replace it" sends the version the dialog names. A launch checks for a newer copy before it saves.
2. **Another version is taken over only with nothing to lose:** no unsaved change and no redo entry. Otherwise the banner stays, with "Load the other version".
3. **The store knows the stored version.** Nodes and footer say when the shown results are of another version or of the graph before unsaved changes. After the graph is replaced, an ended run is not mapped onto the new nodes; a run of the same, unchanged version stays.
4. **Documents added on the Source node** ask for the check again in both modes, and again when processing ends. The node's document list polls while one is pending.
5. **A primary that rewrites the question** drops an excluding rewrite in `technique-ops`, so every way of choosing it applies the rule. A stored clash is shown in the form and can be removed.
6. **"Embedded" and "Skipped (cached)" add up all embedders;** "Not available" if one has no figure.
7. **A run names the version** (see 1); a 409 reads the pipeline again and says nothing was started.
8. **A server copy equal to what was last sent,** or to what is shown, counts as saved.
9. **Save, Run and Export share one save state;** a successful save or loading the other version clears its error.
10. **Keyboard:** focus goes to the canvas after the bin button; Undo and Redo use `aria-disabled`; Delete and Backspace on a control inside a node do nothing.
11. **Unreadable text in a number field** ("8e") is an error, not Auto.
12. **Without a language model** the generator node, its form and the answer badge say "Offline stub model".

Also: an answer older than the last save no longer replaces the canvas; a successful save dismisses the "unsaved changes" warning of a page left meanwhile; "Show the node" in the export dialog ends with the focus on the node.

Decisions:
- Only nodes, edges and settings raise `version`, so two saves in a row, a rename or a change of project raise no false conflict. The builder's project PATCH sends no `expected_version`: it holds no graph.
- "Equal" in 8 allows for what the server adds: schema defaults from the vocabulary, empty values, and `queries_per_month` 1000 (written in `store.ts`).
- 11 covers the builder. `NumberField` reads `validity.badInput`; the chunker node's shared panel already refuses an empty number (checked by hand).

**Changed test:** `store.test.ts` "takes the server's copy once the edits that held it back are undone" made its edit with `updateConfig` and `undo`, which leaves a redo entry that finding 2 says to keep. It now renames and renames back; the expectations are the same. `save-button.test.tsx` adds `dismiss` to its `sonner` mock.

Acceptance: `make check` (2,226 backend, 2 deselected; 745 frontend), `pnpm build`, integration `test_pipelines_crud`, `test_pipeline_runs`, `test_pipeline_resume`, `test_pipeline_services`, `test_pipeline_test_api` (90 passed). By hand, production build, offline stub model, headless Chrome with two windows on one pipeline: a behind window's save refused and then replaced (1); its Run refused with nothing started (7); redo kept until "Load the other version" (2); "(version 4)" and "now version 5" after a save (3); a pasted text on the Source node turned the check to Ready with no edit (4); "8e" and a lone "e" refused (11); Delete and focus (10); the stub wording (12). Screenshots at 360 and 1280 px, light and dark, no horizontal overflow; the console showed the 401 before sign-in and the two expected 409s.

Not verified: findings 5, 6, 8 and the export dialog by hand (tests only); a screen reader; browsers other than Chrome; a real model. `make test-int` was not run as a whole.

Follow-ups:
- A rename made elsewhere raises no version, so a later save still writes the builder's older name.
- `mergeGraph` sets technique lists without `technique-ops`, so a merge can still leave a clashing rewrite (round F3b owns it).
- Number fields outside the builder (project query and chunk panels, visualizer, synthesize dialog) were not checked for unreadable text.
- A successful save does not close an earlier "Not saved" toast; it goes by its own timer.

## Review B5 fixes — compose stack, demo seed, worker — DONE

All 10 findings of the stack review and its points a, e, f, g. No migration and no new dependency.

1. **A benchmark too large for the worker is refused** (400 `too_much_text`) before any text is read. The weight is the project's text (characters, summed in SQL) times every chunker and embedding model, more for small chunks and large vectors. New setting `RETRIVEX_BENCHMARK_MAX_TEXT_MB`, default 10. Evaluation runs, question synthesis and `project.validate` also hold the whole project's text, and get the `RETRIVEX_ANALYZE_MAX_TEXT_MB` check (100), at the request and in the job. The measuring code (`bench/`, `retrieval/memory_backend.py`) is unchanged; the command-line benchmarks have no limit.
2. **The seed claims and waits for the jobs of its own project.** In compose a failed seed is logged in `migrate` and the API starts; a failed migration or preset seed still stops the stack.
3. **Caddy passes one `X-Forwarded-For` entry** (`header_up ... {client_ip}`).
4. **A refused upload of a signed-in user is read before the answer,** up to the largest upload any route takes and within the upload time limits, with no slot and no connection held. Unsigned requests are refused unread.
5. **The web server sends request bodies with `http.request` and `pipeline`,** not `fetch`, so it reads only as fast as the API. Bodyless requests still use `fetch`.
6. **The commit of an upload is shielded;** after a failed commit only files without a row are deleted.
7. **A dataset create or import counts queued syntheses.**
8. **Reprocessing to the same text** keeps it whatever the text limit is now.
9. **`retrivex migrate` waits up to 60 s** for a database that cannot be reached.
10. **The proxy's health check uses its own site,** `127.0.0.1:8081`, which stays when `:3000` becomes a host name.
- a. **SIGTERM puts running jobs back** to `queued` without counting the attempt (also the API's in-process worker); the compose worker has 30 s. A synthesis run again returns the dataset it already stored.
- e. **Extraction takes a turn** like compute does (requests get 429 `busy`, jobs wait).
- f. **The queue prefers owners with nothing running.** One user can still fill both slots when nobody else is waiting; long jobs are not interrupted.
- g. **Project removal locks the project's documents first.**

Changed tests:
- `test_quota.py` `test_synthesis_asks_for_room_before_its_first_model_call` inserts its two datasets directly: with 7, `POST /datasets` refuses them while the synthesis is queued.
- `test_quota.py` `test_two_datasets_at_once_cannot_both_take_the_last_place`: its slowed `require_dataset_room` passes keyword arguments on, which 7 added.
- `test_demo_seed.py` `test_commands` sets the migrate wait to 0, so that its unreachable database does not take 60 s; the assertions are the same.

Benchmark memory, measured as peak resident size of a worker process (base 120–145 MB): one run of 10 MB at 512/50 with `retrivex-hash-384` 774 MB; 5 MB at 128/0 1,491 MB; two runs of 10 MB at once 1,425 MB; of 15 MB 2,062 MB. About 6.4 KB a chunk plus 55 bytes a dimension. With the limit of 10, two of the worst accepted runs take 1.3–1.6 GB of the worker's 3 GB, which leaves the parent, the compute child and an extraction child their room. Two text-only jobs of 100 MB: 1,373 MB.

The claim query with 20,000 queued jobs sorts the queued rows: 16 ms, against 0.14 ms for the old index walk. No index can order by "owner has a running job" without a migration.

The benchmark estimate reads no text, so very many tiny sections or sentences can make more chunks than it counts. Extraction turns mean one user's documents are now extracted one at a time in a process. A paid job that is put back pays again for what it repeats.

In one run of the demo stack:
- With `RETRIVEX_EXTRACTION_TIMEOUT_SECONDS=0.001` the seed failed, `migrate` logged why and exited 0, and the API, web and proxy came up. Without the setting, `make demo` made the seed again (9 documents, 35 chunks, 80 questions).
- `stop worker` during a benchmark of 8 MB took 6.9 s; the job was `queued` with 0 attempts, and after the start it completed with 1. The worker's memory peak was 688 MB.
- A 5 MB upload through Caddy and the web server, while two slow ones ran, got the 429 `too_many_uploads` message with `Retry-After`, three times of three.
- Web server memory peak with two 500 MB batches at once (every file refused by validation): 1,135 MB before, 147 MB after; 57 MB idle.

With `caddy:2-alpine`: a trusted peer's two client addresses reached the upstream as one entry each (before: with Caddy's peer address appended); a forged header from an untrusted peer did not; with `localhost` in place of `:3000` the health site still answered.

Each item's test failed on the old code, except tests that pin what must not change (the framing of `DELETE`, `PATCH` and `PUT` bodies; a commit that did not apply).

Acceptance: `make check` (2,256 backend, 2 deselected; 751 frontend), `pnpm build`, `make e2e` (9 passed); integration `test_demo_seed`, `test_jobs`, `test_quota`, `test_upload_commit`, `test_project_delete_locks`, `test_text_limits`, `test_worker_stop` (55 passed), and before the last edits to the tests those with the job, ingestion, analysis, pipeline, benchmark, evaluation, project and dataset files (245 tests, of which the 3 that failed were in `test_quota` and are fixed).

Not verified: a real host name with a public certificate; a slow or remote client against the drain's time limits in the real stack (unit tests only); the migrate wait against a real database that starts late (unit tests with the real error types looked up by hand); non-Latin text, up to 4 bytes a character, against the memory limits; the API's in-process worker stopping under uvicorn with open event streams; a real model. `make test-int` was not run as a whole.

Follow-ups:
- Creating or importing a dataset loads the whole project's text in the API process, with no size check.
- A commit still running in the database when the existence query answers is not covered by 6.
- A synthesis that runs again reports no spend for the earlier run.

Review by the orchestrator: no change to the code. Added a test that a pipeline run whose worker is stopped goes on in another worker without running its finished nodes again (`test_pipeline_runs.py`). "Known limits" and the job text in `docs/architecture.md`, and the limit of problem 7 in `docs/found-and-fixed.md`, now say what these fixes changed and what is left.

## Review F3b fixes — builder assist tools, landing and analyze pages — DONE

The 10 findings of the F3b review, the refusals of P38a and B4, and the F3a leftovers. Features: F-UI-04, F-UI-33, F-UI-34, F-ING-01, F-EVL-02, F-CHK-03. No migration and no dependency; contract regenerated; no frozen file changed (`lib/api/types.ts` appended to).

1. **The tester tests one connected path,** from one retriever back to its embedder and forward to its reranker and generator. With several retrievers a select picks the path (first connected preset), and the answer names it.
2. **Scores are read from the true cosine similarity,** and not at all after `multi_query` (rank sums).
3. **The notice comes from the stored chunk rows** of the documents the source selects, with the model in the key. New warning `files_without_chunks`.
4. **Merge is computed before it is shown,** under "If you merge", with what stays and that only the first node of a type is changed.
5. **No question without a chosen document.** The server answers 400 `no_documents` to an empty `document_ids` list; the builder's tester was the only caller that could send one.
6. **An added reranker is put on the edges leaving its retriever;** no new validation error.
7. **Starting a check clears the finished one,** so a refusal shows.
8. **The test request carries `rerank.candidates`,** so no note is needed.
9. **Replace keeps the Source settings;** the summary has a "Documents" row.
10. "This can take several minutes"; the front page shows a refused or cancelled analysis.

Refusals: one helper, `lib/refusal.ts`, decides Retry and names a `Retry-After` wait. The server's sentence is shown where the action was. A 409 naming a running analysis follows that job.

Backend: `POST /recommend` returns `choices`, used by `recommendation-graph.ts` in place of its copy of the rule; `/cost/estimate-query` does not charge offline rerankers.

Leftovers: a merge drops a clashing rewrite like every other write; a save sends the name only when it was changed here and takes a rename made elsewhere; a successful save closes an earlier "Not saved" toast. Number fields outside the builder already treat unreadable text (reported as empty) as an error, so no change.

Decisions:
- `files_without_chunks` only appears once the project has a chunk; with none, the tester already says so.
- `POST /projects/{id}/recommend` returns no `choices`: its stored recommendation and answer stay equal. A stored analysis without `choices` no longer offers "Load recommendation".
- Retry is also hidden for `extraction_limit` (seen by hand: the same upload is refused again), `request_too_large` and `no_text`.
- Only `semantic` gets a score insight; with `hyde` it is the similarity to the hypothetical text.

**Changed tests,** each pinning what a finding or the task replaces:
- `test_pipelines_crud` "warns when the project's chunks would be replaced": used the project's setting as truth for a document without chunks; now stores a chunk row (finding 3).
- `recommendation-graph.test.ts`, `fixtures/recommendation.ts`, `assist.test.tsx`: the client's copy of the choices rule is gone, so the fixtures carry the server's `choices`. The shared JSON fixtures are unchanged; `test_recommendation_graph_fixtures.py` changed its docstring only.
- `test-config.test.ts`: the request now carries `candidates` (finding 8).
- `save-button.test.tsx`: an unchanged name is no longer sent (rename leftover).

Acceptance: `make check` (2,246 backend, 2 deselected; 781 frontend), `pnpm build`, integration `test_f3b_review`, `test_pipelines_crud` and ten neighbouring files (169 passed). The new tests failed on the old code, except those that pin what must not change. By hand, production build, offline stub model, headless Chrome: two retrievers, each path tested and named; "Chosen documents" with none (Ask disabled, direct request 400); a merge on a canvas with two rerankers (preview, no new error); an analysis over the text limit refused in place. 360 and 1280 px, light and dark, no horizontal overflow; the console showed only the 401 before sign-in and the two provoked refusals.

Not verified: the other refusals in a browser (tests only); findings 2, 3, 7, 8, 9 and 10 by hand; a screen reader; browsers other than Chrome; a real model. `make test-int` was not run as a whole.

Follow-ups:
- A refused analysis on `/analyze` is shown both in place and as a toast.

## P39a — generated and factual documents — DONE

Features: F-UI-01, F-UI-02, F-UI-03, F-UI-05, F-UI-07, F-UI-09, F-UI-17, F-UI-20, F-UI-21, F-UI-22, F-UI-24
(tags and one new test file for the shell). Documents only besides the `routes` and `docs` commands: no migration, no
dependency, no change of product behaviour.

- `retrivex docs [--check]` writes `docs/api.md` (112 routes, 13 public; auth and model-calling read from the
  dependencies) and the `<!-- generated:NAME -->` blocks of `README.md` and `docs/write-up.md`.
- New: `docs/features.md` (214 IDs: 197 built, 4 partly, 13 deferred), `docs/architecture.md`,
  `docs/found-and-fixed.md`. `scripts/feature-coverage.sh --strict` reads `features.md`, so it works without the
  specification.

Decisions:
- The verdict sentence comes from `bench/results/heldout_comparison.json` first and from the in-sample calibrations only
  when there is no held-out result. The keyword parity figure in the blocks is computed from the parity results.
- `docs/write-up.md` does not exist yet (P39b writes it); `--check` skips a file that does not exist. `README.md` has
  the three blocks already; P39b keeps the markers when it rewrites the text.
- The test for home-directory paths skips `RESEARCH.md`, which holds such paths and is never edited.
- "built" in `features.md` means code and a tagged test. The tags that existed before this phase were not read again.
- Partly built: F-EMB-01 (no Voyage provider), F-RRK-06 (the FlashRank name runs BM25, D24), F-UI-01 (no fade-in
  between pages), F-UI-47 (pgvector only).

IDs without a proving test: the 13 deferred ones, F-RET-07, 08, 10, 12, 13, 14, 15, 16, F-RRK-04, 09, F-CHK-13,
F-UI-18, F-UI-29. Every other ID has a tag.

Acceptance: `make check` exit 0 (backend 2,290 passed, 1 skipped, 2 deselected; frontend 750 tests in 68 files);
`retrivex docs --check` up to date; `feature-coverage.sh --strict` 201 of 201. Every test named in `found-and-fixed.md`
was run: 105 unit, 35 integration (database `rtx_p37_1`) and 7 frontend tests passed.

Not verified: the whole integration suite; `docker compose config` on an exported bundle (no Docker in this round); the
Mermaid diagram was not rendered; the statements of `architecture.md` were checked by reading the code, not by running
the stack.

Product bugs: none new found. The known ones are listed under "Known limits" in `architecture.md`.

## P39b — README, write-up, public readiness, workflow — DONE

Features: none new. Documents, one workflow, tests; one sentence of a generated block corrected. No migration, no
dependency, no change of product behaviour.

- New `README.md` and `docs/write-up.md` (their tables and the verdict come from `retrivex docs`), a short
  `frontend/README.md`.
- `.github/workflows/check.yml`: `make setup` and `make check` for a pull request or by hand, never on a push.
  `tests/unit/test_check_workflow.py` checks triggers, permissions, timeout and the pinned actions.
- `tests/unit/test_docs_sync.py`: every relative link in tracked Markdown resolves, heading anchors included; the two
  documents keep their generated blocks.

Decisions:
- Actions pinned to the commit of their newest release on 2026-12-25 (`git ls-remote`; `pnpm/action-setup` has an
  annotated tag, so the peeled commit): checkout v7.0.1, setup-uv v10.4.2, pnpm/action-setup v6.1.1, setup-node v7.2.0.
  Their `action.yml` files declare the inputs used.
- The workflow passes `NVM=` to make, so that an nvm on the runner cannot replace the Node that the job set up.
- The contextual block said the context was the title and heading path. The code also adds the section's first
  sentence; the block says so now.
- The README and the write-up point to "Known limits" in `architecture.md` and do not repeat its items.
- The README says that an `OPENAI_API_KEY` already in the shell turns the hosted model on outside the demo.
- Nothing was archived or deleted and no licence was added: the owner has not answered.

Open questions for the owner, before the repository goes public:
1. **Licence.** None has been chosen, so the code may not be reused. The plan suggests MIT.
2. **Origin of the specification.** Was the earlier product it describes entirely yours? If not, the plan recommends
   archiving the specification.
3. **E-mail address in the commits.** Accept that it becomes public, or publish a fresh repository from a clean
   snapshot, which loses the history.
4. **`RESEARCH.md`, `BUILD_PLAN.md` and the specification:** keep or archive. `RESEARCH.md` holds a home-directory
   path and notes not written for readers; the plan recommends archiving it. It stays in the git history either way.

Also before the switch (P39 plan, section 6): run `gitleaks` over the whole history, and check that the follow-ups in
this log that name weaknesses are fixed or listed under "Known limits".

Acceptance: `make check` exit 0 (backend 2,301 passed, 2 deselected, none skipped; frontend 750 tests in 68 files);
`retrivex docs --check` up to date; `feature-coverage.sh --strict` 201 of 201. The quick start was followed from a fresh
clone: `make setup`, `make check` (same counts), `retrivex migrate` on an empty database, the API and the web app;
then registration, sign-in, a project and one upload that the in-process worker made ready, all through the web app's
proxy. Differences from the README: `make db-up` was skipped (the database was already running), a test database was
named in `RETRIVEX_DATABASE_URL`, the ports were 8111 and 3111 (the API's own command in place of `make dev-api`),
and the package caches of this machine were warm.

Not verified: the workflow has never run; `make db-up` and `make demo` (another builder had Docker); the steps for the
recording were written from the code, not walked in a browser; no screenshot or GIF exists; `gitleaks` was not run.
The figures of the write-up that are not in generated blocks were copied from the named files; no test checks them.
The orchestrator compared them with those files on 2026-12-25 and added the cross-encoder figures with the hash.

## Publication copy — licence, history without two files — DONE

The owner answered the four open questions of P39b on 2026-12-25:
1. **Licence:** MIT (`LICENSE`, `backend/pyproject.toml`, `frontend/package.json`).
2. **Origin of the specification:** the earlier product was entirely the owner's.
3. **E-mail address in the commits:** stays.
4. **Files:** `BUILD_PLAN.md` stays; `RESEARCH.md` and the specification are left out, of the history too.

- This repository is a copy of the first one, filtered with `git filter-repo`: same commits, dates, tags and messages,
  new commit IDs. `docs/commit-ids.md` maps the IDs named in results, reports and this log. Those records were not edited.
- `test_features_doc.py` compared `features.md` with the specification and would now be skipped. The 202 IDs of its
  inventory table are in `backend/tests/fixtures/spec_feature_ids.txt`, and the test reads that and never skips.
- The home-directory path test has no exception any more.
- `scripts/spec-slice.sh` needs `SPEC=/path/to/spec.md`.

Later the same day: `docs/media/` holds a recording and three screenshots of the demo stack (`make demo` from this
repository, headless Chromium, no page errors), and the README shows them in place of the recording steps.
- Follow-up seen while recording: at 1440 px, once a run opens the "Last run" panel, the builder's minimap covers the last
  nodes of the seeded pipeline.

README layout, 2026-12-25: a banner and a flow diagram in two themes (`docs/media/banner-*.svg`, `flow-*.svg`), drawn in the
app's colours with letters as outlines of the Geist font; badges, navigation and tables; the recording moved to the top.
The generated blocks and the stated limits are unchanged; the list of what is not built is behind a fold, with its counts
above it.
