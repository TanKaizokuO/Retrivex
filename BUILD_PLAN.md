# Retrivex: Build Plan

Plan date: 2026-12-18. Source of truth: `Retrivex-FEATURE_SPEC.md` (called "the spec", 6,888 lines, 202 features) and `RESEARCH.md`.
Audience: builder agents (Claude Sonnet, about 150k usable context each). Each phase below is one builder task: at most about 10 hand-written files or 30 edits, plus tests.

**Do not read the spec whole.** It is about 170k tokens and will overflow your context. Read only the line ranges your phase lists (`sed -n 'A,Bp' Retrivex-FEATURE_SPEC.md`, or the Read tool with offset and limit). After P00 you can also run `scripts/spec-slice.sh F-XXX-NN ...`.

---

## 1. What Retrivex is, stack, repo layout

### 1.1 Product summary

Retrivex helps engineers design, run and evaluate retrieval-augmented generation (RAG) pipelines on their own documents (spec 1.1, lines 67-69). The user flow:

1. Upload a corpus (file, ZIP or folder).
2. Retrivex profiles the corpus and recommends a pipeline: chunking, embedding, retrieval, reranking and generation, each with reasons.
3. The user builds and runs the pipeline in a visual builder.
4. The user evaluates the results and checks cost estimates.
5. The user exports the pipeline as a standalone app.

The rebuild adds the RESEARCH.md differentiators:
- **Measured benchmark harness.** A golden set and a chunking × retrieval × reranker sweep that reports hit@k, MRR, nDCG, latency and cost.
- **Recommender calibration.** The recommendation is compared with the measured winner.
- **Contextual chunking.** It is wired up and A/B tested.
- **Demo.** Auth, a seeded corpus and a one-command Docker start.
- **"Found and fixed" write-up.** It covers the spec's known silent failures (spec 8.0, lines 3818-3836).

### 1.2 Stack (chosen; the spec names its current stack in 1.7, lines 187-197)

| Layer | Choice | Why |
|---|---|---|
| API | Python 3.12, FastAPI, Pydantic v2, uvicorn | Matches the spec's current build; best ecosystem for RAG work |
| DB | PostgreSQL 16 + pgvector (image `pgvector/pgvector:pg16`) | Spec requires vector and full-text in one relational DB. **No SQLite** (PQ-18): the in-memory substitute hid defects (9.0). |
| ORM / migrations | SQLAlchemy 2.0 async (asyncpg), Alembic, hand-written migrations | PQ-13: migrations are the only schema path; no runtime `create_all` |
| Packaging | `uv` (one `pyproject.toml`, `uv.lock`), optional extra `local` for sentence-transformers | Reproducible installs (8.0 project-wide) |
| Background work | Postgres-backed job table + in-process async worker (`FOR UPDATE SKIP LOCKED`), restart-safe | PQ-02 without adding Redis or a broker |
| Progress channel | Server-Sent Events (`GET /api/v1/jobs/{id}/events`) | Simpler than WebSocket and works through the Next proxy (F-PRJ-13) |
| LLM gateway | Own thin layer: `fake` (deterministic, offline) and `openai_compat` (httpx; works with OpenAI, LiteLLM proxy, Ollama, OpenRouter) | No keys can be assumed; one interface for all callers |
| Embeddings | `hash` (deterministic feature-hashing, offline default, 384-d), `openai`, `cohere` (httpx), `local` (sentence-transformers, optional extra) | Offline tests and benchmark; real providers opt-in by env var |
| PDF / DOCX | `pdfplumber` (MIT), `python-docx` | Line-preserving text, tables, char geometry for later |
| Frontend | Next.js 15 App Router, React 19, TypeScript strict, Tailwind v4, Radix primitives, TanStack Query, `openapi-fetch` + `openapi-typescript`, `@xyflow/react`, `zustand`, `recharts`, `sonner` | Matches the spec's current frontend; React Flow for the canvas |
| FE tests | Vitest + Testing Library; Playwright (chromium) e2e in P38 | |
| Lint / type | ruff, mypy; ESLint, `tsc --noEmit` | |
| Containers | Docker Compose: `db`, `migrate` (one-shot: migrate + optional demo seed), `api`, `web` | One command: `docker compose up --build` |

### 1.3 Repository layout (repo root = this directory)

```
Retrivex/
  Retrivex-FEATURE_SPEC.md  RESEARCH.md  BUILD_PLAN.md       # inputs; never edit the spec
  AGENTS.md  CLAUDE.md  README.md  Makefile  .gitignore  .editorconfig  .env.example
  compose.yaml               # full stack, db port NOT published
  compose.dev.yaml           # dev/test override: publishes db on 127.0.0.1:54329
  scripts/                   # spec-slice.sh, feature-coverage.sh, make_fixtures.py, smoke-stack.sh
  samples/corpus/            # demo + benchmark corpus (authored in P16)
  samples/golden/            # golden QA sets (JSONL)
  bench/sweeps/  bench/results/   # sweep specs, committed benchmark outputs
  docs/                      # decisions.md, build-log.md, prompts.md, architecture.md,
                             # found-and-fixed.md, benchmark-report.md, api.md
  backend/
    pyproject.toml  uv.lock  alembic.ini  Dockerfile
    src/retrivex/
      main.py  config.py  errors.py  logging.py  ratelimit.py  cli.py
      db/            base.py session.py models/*.py migrations/{env.py,versions/}
      auth/          security.py deps.py routes.py
      jobs/          queue.py worker.py routes.py
      api/           one router module per area (projects, documents, chunks, ...)
      ingest/        validation.py storage.py extract_pdf.py extract_docx.py extract_text.py archive.py processing.py
      providers/     embeddings/{base,hash,hosted,local,catalogue}.py  llm/{base,fake,openai_compat}.py
      chunking/      base.py registry.py text_utils.py fixed.py sentence.py paragraph.py recursive.py
                     heading.py code_aware.py sentence_window.py semantic.py contextual.py
      retrieval/     base.py pg_backend.py memory_backend.py strategies.py sentence_window.py ensemble.py
                     augment.py registry.py trace.py
      rerank/        base.py simple.py bm25.py cross_encoder.py llm.py cascade.py registry.py
      generation/    prompts.py answer.py judge.py
      evaluation/    schemas.py metrics.py chunk_quality.py runner.py
      cost/          pricing.py estimate.py
      bench/         golden.py synth.py config.py sweep.py report.py calibrate.py cli.py
      analysis/      signals.py classify.py decision.py service.py profiler_llm.py
      recommend/     vocabulary.py stages.py confidence.py why_not.py engine.py selector_llm.py explain.py
      guide/         catalogue.json decision_trees.json service.py
      presets/       builtin/*.json service.py graph.py
      pipeline/      schema.py validate.py nodes.py runner.py
      services/      cross-area orchestration (chunking_service, query_service, ...)
      export/        generator.py templates/*.j2
    tests/  unit/  integration/  fixtures/
  frontend/
    package.json pnpm-lock.yaml next.config.ts tsconfig.json Dockerfile vitest.config.ts playwright.config.ts
    src/app/...  src/components/...  src/lib/api/{openapi.json,schema.d.ts,client.ts}  src/lib/...
    e2e/
```

---

## 2. Scope decision

### 2.1 MVP: 189 of 202 spec features, plus 10 new features

Everything in spec section 2 (lines 199-406) is in the MVP **except the 13 deferred IDs in 2.2**. Several `[PARTIAL]` features are delivered in their corrected form, as the spec requires. Where the plan replaces a mechanism, the replacement covers the same ID:

- EVL-10's mock script is replaced by the real benchmark harness.
- RRK-05 BGE becomes a model option of the cross-encoder reranker.
- RRK-06 is delivered as a real BM25 reranker. The FlashRank model itself is deferred.
- PRJ-13 is delivered with SSE instead of WebSocket.
- PIP-08 placeholder nodes are replaced by graph validation that rejects unknown types.
- UI-47 shows pgvector as the only vector store, read-only.
- UI-05: the marketing statistics are replaced by measured benchmark numbers.

New features (IDs used in tests and commits):

| ID | Feature | Phase |
|---|---|---|
| X-AUTH-01 | Email/password auth, JWT session cookie, per-owner scoping, admin role (PQ-01) | P02 |
| X-RL-01 | Enforced per-user rate limit on model-calling endpoints | P02 |
| X-JOB-01 | Durable, restart-safe job queue with retries, progress and cancel | P03 |
| X-OFF-01 | Offline deterministic providers: `hash` embedder and `fake` LLM | P04 |
| X-TRC-01 | Per-stage run trace: timings, provider, model, tokens, cost | P11 |
| X-BEN-01 | Sample corpus + curated golden set with span-level relevance | P16 |
| X-BEN-02 | Synthetic golden-set generator | P16 |
| X-BEN-03 | Benchmark sweep harness (CLI + API + UI) | P17, P18, P37 |
| X-BEN-04 | Recommender calibration against measured winners | P22 |
| X-BEN-05 | Contextual-chunking A/B | P22 |
| X-CT-01 | OpenAPI contract: typed generated FE client + drift check | P28 |
| X-DEMO-01 | One-command Docker stack with seeded demo user, corpus and results | P38 |

### 2.2 Deferred (13 IDs): later phases L1-L3

- **L1 advanced LLM retrievers.** F-RET-07 contextual compression, F-RET-08 self-query, F-RET-10 time-weighted, F-RET-12 sub-query, F-RET-13 step-back, F-RET-14 adaptive, F-RET-15 corrective, F-RET-16 document-summary.
- **L2 hosted and slow rerankers.** F-RRK-04 Cohere rerank, F-RRK-09 pairwise LLM.
- **L3 PDF geometry.** F-CHK-13 PDF chunk visualization, F-UI-18 visualizer shortcut for a single PDF, F-UI-29 PDF overlay and hit-testing.

Reason: these features are LLM-heavy and cannot be measured meaningfully offline (L1, L2), or they need pdf.js geometry work that adds no benchmark value (L3). The core demo does not depend on any of them. The registry and guide list them as `available: false` with a reason, so nothing is silently missing.

Other later phases, outside the spec: L4 real-provider benchmark run (needs keys), L5 late chunking, ColPali, an MCP server, and a pipeline side-by-side comparison view (PQ-05).

### 2.3 Minimum demoable cut (if time runs out)

Phases P00-P22 give a working CLI and API with the benchmark results. Add P28-P31, P37 and P38 for the UI demo. Phases P23-P27 and P32-P36 come after that.

---

## 3. Phases

Notation:
- **Spec** lists line ranges in `Retrivex-FEATURE_SPEC.md`. "s3" is the feature spec; "s10" is the acceptance criteria.
- Paths are relative to the repo root.
- `B:` means run from `backend/`; `F:` means run from `frontend/`.
- Every phase also has two implicit acceptance checks:
  - `make check` must pass.
  - If the phase touched DB code, `make test-int` must pass.
- File counts exclude lockfiles, generated files and data fixtures.

Migration numbering is fixed so phases never collide:

| Migration | Phase |
|---|---|
| 0001_extensions | P01 |
| 0002_users_projects | P02 |
| 0003_jobs | P03 |
| 0004_documents | P05 |
| 0005_chunks | P09 |
| 0006_datasets | P16 |
| 0007_evaluations | P18 |
| 0008_pipelines | P24 |
| 0009_presets | P26 |

### P00: Scaffold, tooling, repo guides
- **Goal:** an empty but green repo that every later phase builds on.
- **Features:** none (infrastructure).
- **Spec:**
  - 1-64 (header)
  - 3838-3852 (project-wide limitations: hygiene, Docker, locks)
  - 4183-4197 (9.0 cross-cutting)
- **Do:**
  1. `git init -b main` in the repo root. Never add a remote.
  2. Create `.gitignore`: Python, Node, `.env`, `uploads/`, `.venv`, `node_modules`, `.next`, `bench/results/**/cache`.
  3. Create `.editorconfig` and `.env.example`, with every `RETRIVEX_*` key from section 4.4 and its default.
  4. Write `AGENTS.md`, the canonical repo guide. It summarises section 4 of this plan: commands, conventions, phase protocol, "never read the spec whole", never push. Write `CLAUDE.md` with the single line `@AGENTS.md` plus one sentence.
  5. Write `README.md` as a stub. Write `docs/decisions.md` by copying section 5 of this plan. Create `docs/build-log.md` with a header and a P00 entry.
  6. Write `scripts/spec-slice.sh ID...`. For each ID it prints the s3 block (the `### F-ID` header up to the next `###`/`##` header) and the s10 block, which is the second occurrence of the same header. It also prints `grep -n` hits for the ID in lines 3816-4292 (sections 8 and 9). Use awk; no dependencies.
  7. Write `scripts/feature-coverage.sh`. It greps `covers: F-` and `covers: X-` in `backend/tests` and `frontend/src`/`frontend/e2e`, and prints IDs from section 2 that are not covered. It is informational until P39.
  8. Backend: create `backend/pyproject.toml`.
     - Runtime dependencies: fastapi, uvicorn[standard], pydantic-settings, sqlalchemy[asyncio], asyncpg, alembic, pgvector, httpx, pyjwt, argon2-cffi, python-multipart, pdfplumber, python-docx, numpy, typer, jinja2, sse-starlette.
     - Dev dependency group: pytest, pytest-asyncio, hypothesis, respx, ruff, mypy, reportlab, types-* as needed.
     - Optional extra `local`: sentence-transformers.
     - Console script `retrivex = retrivex.cli:app`.
     - ruff config: line-length 100, rules `E,F,I,B,UP,SIM,ASYNC,RUF`.
     - mypy config: `disallow_untyped_defs = true` for `src`.
     - pytest config: markers `integration` and `local_models`; `asyncio_mode = auto`.
  9. Create `backend/src/retrivex/{__init__,main,cli}.py`. `main.py` has a FastAPI app factory with `GET /api/v1/health` returning `{status:"ok"}`; `cli.py` is a Typer app with a `version` command. Add `backend/tests/unit/test_smoke.py`. Run `uv lock`.
  10. Frontend: `source ~/.nvm/nvm.sh && pnpm create next-app@latest frontend --ts --tailwind --eslint --app --src-dir --use-pnpm --import-alias "@/*" --yes` (if a flag is rejected, answer the prompts non-interactively with the same choices). Add vitest, @testing-library/react and jsdom. Add package scripts `typecheck` (`tsc --noEmit`), `test` (`vitest run`) and `lint`. Add one sample test, `src/lib/utils.test.ts`.
  11. Write `compose.yaml` with only the `db` service: `pgvector/pgvector:pg16`, credentials from env with dev defaults in `.env.example`, a healthcheck, and a named volume. Write `compose.dev.yaml`, which publishes `127.0.0.1:54329:5432`.
  12. Write the `Makefile`, with `SHELL := /bin/bash`. Frontend targets prefix `source $$HOME/.nvm/nvm.sh >/dev/null 2>&1;`. Targets:
      - `setup`: `uv sync` + `pnpm install`
      - `lint`, `typecheck`, `test`: backend unit + frontend unit
      - `check`: lint + typecheck + test
      - `db-up`, `db-down`: dev compose
      - `test-int`: starts the db, creates the `retrivex_test` DB if missing, and runs `uv run pytest -m integration` with `RETRIVEX_TEST_DATABASE_URL=postgresql+asyncpg://retrivex:retrivex@127.0.0.1:54329/retrivex_test`
      - `dev-api`, `dev-web`
- **Files (hand-written):** .gitignore, .env.example, AGENTS.md, CLAUDE.md, Makefile, compose.yaml, compose.dev.yaml, scripts/spec-slice.sh, scripts/feature-coverage.sh, backend/pyproject.toml, backend/src/retrivex/main.py, cli.py, plus stubs.
- **Acceptance:**
  - `make setup && make check`
  - `make db-up && docker compose -f compose.yaml -f compose.dev.yaml ps` shows db healthy
  - `scripts/spec-slice.sh F-CHK-03` prints lines 851-860 and 4482-4486
  - `git log --oneline | wc -l` ≥ 1
- **Depends on:** nothing.

### P01: Platform core: settings, error envelope, logging, DB, migrations, health
- **Features:** F-PRJ-10, F-PRJ-11, F-PRJ-12.
- **Spec:**
  - 588-625 (s3)
  - 4366-4386 (s10)
  - 3494-3529 (6.3 configuration)
  - 6349-6366 (B.5 error codes)
  - 3838-3852
- **Build:**
  - `config.py`: pydantic-settings; env prefix `RETRIVEX_`; `DEBUG=false` by default; `SECRET_KEY` required when `ENVIRONMENT=production`; CORS origins from env.
  - `errors.py`: one envelope `{"error":{"code","message","request_id","details"}}` for HTTPException, validation and unhandled errors. A 500 returns a generic message; the details are logged with the request id.
  - `logging.py`: JSON lines with request id, method, path, status and duration. Never log document content.
  - `db/base.py`, `db/session.py`: async engine; per-request session dependency.
  - Alembic `env.py` (async) and migration `0001_extensions` (`CREATE EXTENSION IF NOT EXISTS vector`).
  - `api/health.py`:
    - `GET /api/v1/health`: liveness.
    - `GET /api/v1/health/ready`: runs a real `SELECT 1` through `text()`; returns 503 when the DB is down.
  - Root `GET /` returns `{name, version, docs}`.
  - Integration fixture `tests/integration/conftest.py`: runs `alembic upgrade head` once per session against `RETRIVEX_TEST_DATABASE_URL` and truncates all tables between tests. It **skips with a loud reason** when the variable is unset.
- **Files:** config.py, errors.py, logging.py, db/base.py, db/session.py, db/migrations/env.py, db/migrations/versions/0001_extensions.py, alembic.ini, api/health.py, main.py (modify), tests/unit/test_errors.py, tests/integration/{conftest.py,test_health.py}.
- **Acceptance:**
  - `B: uv run pytest tests/unit/test_errors.py`
  - `make test-int` (test_health covers ready=ok, and a forced DB failure gives 503)
  - `B: uv run alembic upgrade head` against the dev DB
- **Depends on:** P00.

### P02: Auth, ownership, rate limiting, project CRUD
- **Features:** X-AUTH-01, X-RL-01, F-PRJ-01.
- **Spec:**
  - 412-435, 4297-4305
  - 3106-3114 (roles)
  - 3199-3214 (Project entity)
  - 4199-4214 (9.1 auth, rate limit, pagination)
- **Build:**
  - `users` table: email unique, argon2 hash, role `user|admin`.
  - `projects` table: the spec fields plus `owner_id`; timestamps timezone-aware.
  - Auth endpoints under `/api/v1/auth`: `register` (toggle `RETRIVEX_ALLOW_REGISTRATION`, default true), `login` (sets the httpOnly SameSite=Lax cookie `retrivex_session` with a JWT, HS256, 7 days), `logout`, `me`. A Bearer header is also accepted.
  - `current_user` dependency. Every owned resource is fetched through an `owned_or_404` helper: other users' resources return **404**.
  - `ratelimit.py`: in-process sliding window per user, `RETRIVEX_RATE_LIMIT_PER_MINUTE=100`, applied by a dependency `limit_model_calls`. Over the limit it returns 429 with code `rate_limited`. Later phases attach it to every model-calling route.
  - Projects:
    - create, list (paginated `{items,total,page,per_page}`, status filter validated against `active|archived`, newest first by `updated_at`), detail, PATCH, DELETE.
    - DELETE cascades rows. File cleanup is wired in P05.
  - `retrivex create-user --email --password --admin` CLI command.
- **Files:** db/models/{user,project}.py, migrations 0002, auth/{security,deps,routes}.py, ratelimit.py, api/projects.py, schemas/projects.py, cli.py (modify), tests/integration/{test_auth,test_projects}.py, tests/unit/test_ratelimit.py.
- **Acceptance:** `make test-int`. Tests cover:
  - a user cannot read or delete another user's project (404)
  - unauthenticated requests get 401
  - the 101st call in a minute gets 429
  - pagination works
  - an invalid status gets 422
- **Depends on:** P01.

### P03: Durable job queue and progress channel
- **Features:** X-JOB-01, F-PRJ-13.
- **Spec:**
  - 626-632, 4387-4392
  - 560-576 (queue semantics to fix)
  - 4205 and 4210 (9.1 job system, progress channel)
- **Build:**
  - `jobs` table: id, owner_id, kind, status (`queued|running|completed|failed|cancelled`), payload, result, error, progress 0-100, message, attempts, max_attempts (3), run_after, locked_by, heartbeat_at, timestamps.
  - `jobs/queue.py`:
    - `enqueue`
    - `claim` (`FOR UPDATE SKIP LOCKED`)
    - `heartbeat`, `set_progress`
    - `complete`, `fail` (retry with exponential backoff until attempts are exhausted)
    - `cancel`
    - `requeue_stale` (running with heartbeat older than 60 s goes back to queued; called at startup and periodically)
  - `jobs/worker.py`:
    - handler registry `@register("kind")`
    - asyncio worker loop started in the FastAPI lifespan when `RETRIVEX_RUN_WORKER=true` (default true); concurrency `RETRIVEX_WORKER_CONCURRENCY=2`
    - standalone `retrivex worker` CLI
    - `run_until_idle()` for tests
  - `jobs/routes.py`:
    - `GET /jobs/{id}`, `GET /jobs?kind&status`, `POST /jobs/{id}/cancel`
    - `GET /jobs/{id}/events`: SSE that emits `progress` on change and a final `completed|failed|cancelled` event. The server polls the row every 0.5 s; closes on a terminal state or client disconnect.
  - Handlers must check `is_cancelled()` between units of work.
- **Files:** db/models/job.py, migration 0003, jobs/{queue,worker,routes}.py, main.py (modify), cli.py (modify), tests/integration/{test_jobs,test_job_events}.py.
- **Acceptance:** `make test-int`. Tests cover:
  - an enqueued no-op job completes
  - a failing handler retries and then fails with its error text
  - a stale job is requeued
  - cancel works
  - SSE yields ≥1 progress event and a terminal event
  - another user's job returns 404
- **Depends on:** P02.

### P04: Providers: embeddings and LLM gateway (offline-first)
- **Features:** F-EMB-01, F-EMB-02, F-EMB-03, F-EMB-04, F-EMB-06, F-QRY-04, X-OFF-01.
- **Spec:**
  - 985-1014, 1021-1027 (s3)
  - 4560-4581, 4588-4593 (s10)
  - 1629-1649, 4830-4834
  - 3536-3573, 3608-3618 (integrations)
  - 6315-6329 (B.3 catalogue)
- **Build:**
  - `providers/embeddings/base.py`: `Embedder` protocol with `model_id`, `dim`, `async embed_documents(list[str])`, `async embed_query(str)`, batch size and price. Factory `get_embedder(model_id)`. A model whose provider is not configured raises a typed `ProviderUnavailable`; there is no silent fallback.
  - `hash.py`: model ids `retrivex-hash-384` (default) and `retrivex-hash-768`.
    - Lowercase word tokens, light suffix stripping, unigrams + bigrams.
    - Signed feature hashing with blake2b, sublinear tf, L2 normalisation.
    - Deterministic across runs and machines.
  - `hosted.py`: OpenAI (`text-embedding-3-small`/`-large`) and Cohere (`embed-english-v3.0`, `embed-v4.0`; correct `input_type` `search_document` vs `search_query`) via httpx. Batching to provider limits, 30 s timeout, 3 retries with backoff, per-batch errors raised with an index.
  - `local.py`: sentence-transformers models (`all-MiniLM-L6-v2`, `BAAI/bge-small-en-v1.5`); importable only with the `local` extra, otherwise `ProviderUnavailable`.
  - `catalogue.py`: lists only instantiable models, with dim, max tokens, price per 1M tokens, quality tier, `requires_key` and `available` (computed from env). This resolves PQ-10.
  - `providers/llm/base.py`:
    - `LLM` protocol `complete(messages, *, task, model, temperature, max_tokens, json_schema=None) -> LLMResult(text, provider, model, usage, cost_usd, latency_ms)`
    - `complete_json(schema: type[BaseModel], ..., fallback)` returns `(value, source: "llm"|"fallback", error)`: validate, retry once, then fall back.
    - A null reply is handled centrally.
    - Factory `get_llm()`: `openai_compat` if `RETRIVEX_LLM_BASE_URL` or `OPENAI_API_KEY` is set, else `fake`.
  - `fake.py`: `FakeLLM` dispatches on `task` (a str enum `LLMTask`) to deterministic handlers. P04 implements `generic` (echo of the first user line) and `answer` (extractive: the top 2 context sentences by token overlap). Later phases add handlers for their tasks.
    - Every result has `provider="fake"`, so outputs are always labelled.
  - `openai_compat.py`: chat completions over httpx; JSON mode when a schema is given; timeout and retries.
- **Files:** providers/embeddings/{base,hash,hosted,local,catalogue}.py, providers/llm/{base,fake,openai_compat}.py, tests/unit/{test_embeddings,test_llm}.py.
- **Acceptance:** `B: uv run pytest tests/unit/test_embeddings.py tests/unit/test_llm.py`. Tests cover:
  - hash embeddings are deterministic and unit-norm
  - cos(related) > cos(unrelated) on 3 fixed pairs
  - respx-mocked OpenAI and Cohere, including retry on 429 and the Cohere query input type
  - a null reply is handled
  - `complete_json` falls back on invalid JSON and reports `source="fallback"`
  - the catalogue contains no un-instantiable entries
- **Depends on:** P00 (no DB).

### P05: Documents: upload validation, storage, CRUD
- **Features:** F-DOC-01, F-DOC-02, F-DOC-03, F-DOC-09, F-DOC-10, F-PRJ-02.
- **Spec:**
  - 633-672, 785-804, 436-450 (s3)
  - 4393-4414, 4453-4466, 4306-4311 (s10)
  - 3215-3230 (Document entity)
  - 6277-6298 (B.1 type map)
  - 6205-6276 (A.1 constants, skim)
- **Build:**
  - `documents` table: the spec fields plus `owner_id`, `status` (`pending|processing|ready|failed`), `error`, `sha256` and `page_count`; `file_path` is never serialised.
  - `ingest/validation.py`:
    - extension map from B.1
    - magic-byte sniffing for PDF, ZIP/DOCX and text (UTF-8 decodable, no NULs)
    - `MAX_UPLOAD_SIZE_MB=100` enforced while streaming
    - legacy `.doc` rejected with 415 and the message "Legacy .doc is not supported; save as .docx"
  - `ingest/storage.py`: random 32-hex stored name under `RETRIVEX_UPLOAD_DIR/<owner>/<project>/`, plus delete.
  - Endpoints:
    - `POST /projects/{id}/documents` (single upload, 201, status pending)
    - `POST /documents` (standalone upload, project null, owned by the user; used by quick analysis)
    - `GET /projects/{id}/documents` and `GET /documents` (paginated, `file_type` filter, chunk_count)
    - `GET /documents/{id}` (with extracted text)
    - `GET /documents/{id}/content` (original bytes, correct content type)
    - `DELETE /documents/{id}` (row, chunks, **stored file**, recompute project counters)
  - Project delete also removes the stored files.
  - `services/project_stats.py`: `recompute(project_id)`.
- **Files:** db/models/document.py, migration 0004, ingest/{validation,storage}.py, api/documents.py, schemas/documents.py, services/project_stats.py, api/projects.py (modify delete), tests/unit/test_validation.py, tests/integration/test_documents.py.
- **Acceptance:** `make test-int` + unit. Tests cover:
  - a fake PDF (wrong magic) is rejected
  - an oversize upload gives 413
  - `.doc` gives 415
  - the file is gone from disk after delete
  - project counters are updated
  - the detail response has no `file_path`
- **Depends on:** P02.

### P06: Extraction, ZIP and folder ingestion, background processing
- **Features:** F-DOC-04, F-DOC-05, F-DOC-06, F-DOC-07, F-DOC-08, F-ANL-01.
- **Spec:**
  - 673-784 (s3)
  - 4415-4452 (s10)
  - 1981-2012, 5017-5024 (ANL-01)
  - 3582-3593 (PDF and DOCX integrations)
- **Build:**
  - `extract_pdf.py` (pdfplumber):
    - keeps line and block breaks (fixes ANL-01)
    - per-page char offsets in `metadata.pages=[{page,start,end}]`
    - headings from font-size outliers into `metadata.headings=[{text,level,start}]`
    - tables rendered as Markdown pipe tables, inserted in reading order, with spans in metadata
    - PDF metadata
    - encrypted PDF fails with a clear message
    - a PDF with no text layer fails with "no text layer (OCR not supported)"
  - `extract_docx.py`: paragraphs, heading styles to `#` levels, tables to Markdown.
  - `extract_text.py`: txt, md, code and csv as UTF-8 with replacement; html with tags stripped.
  - `archive.py`:
    - streaming ZIP extraction with real uncompressed-byte counting (limit `RETRIVEX_ZIP_MAX_TOTAL_MB=500`, `RETRIVEX_ZIP_MAX_ENTRIES=1000`)
    - zip-slip guard; nested zips, `__MACOSX` and dotfiles skipped
    - **every skipped or failed entry reported** with a reason
  - `processing.py`: job handler `document.process` moves the document pending → processing → ready or failed with `error`, extracting in a thread (`anyio.to_thread`). Every upload enqueues it.
  - Endpoints:
    - `POST /projects/{id}/documents/zip` and `POST /projects/{id}/documents/batch` (folder, multiple files)
    - both return 201 `{documents:[...], failed:[{filename,reason}], skipped:[...]}`, or 422 if all failed
    - `POST /documents/{id}/reprocess` to retry
  - `scripts/make_fixtures.py` generates `backend/tests/fixtures/docs/{report.pdf (2 pages, a heading, a 3x3 table), guide.docx, notes.md, code.py, faq.txt}`. Commit the outputs.
- **Files:** ingest/{extract_pdf,extract_docx,extract_text,archive,processing}.py, api/documents.py (modify), scripts/make_fixtures.py, tests/unit/{test_extract,test_archive}.py, tests/integration/test_ingest_jobs.py.
- **Acceptance:** `B: uv run pytest tests/unit/test_extract.py tests/unit/test_archive.py` and `make test-int`. Tests cover:
  - PDF text keeps newlines
  - the table appears as Markdown
  - a zip bomb (declared small, actually large) stops at the limit
  - 1,200 entries: 1,000 accepted and 200 reported skipped
  - a corrupt DOCX gives status failed with an error
  - reprocess works
- **Depends on:** P03, P05.

### P07: Chunking registry, basic chunkers, invariant suite
- **Features:** F-CHK-01, F-CHK-03, F-CHK-04, F-CHK-05, F-CHK-06.
- **Spec:**
  - 805-891 (s3)
  - 4467-4503 (s10)
  - 6299-6314 (B.2 catalogue)
  - 6205-6276 (A.1 constants)
  - 4188 (9.0 invariant suite)
- **Build:**
  - `chunking/base.py`:
    - `Chunk(text, start_char, end_char, index, metadata)`; **invariant: `text == source[start_char:end_char]`**
    - `ChunkConfig` (pydantic): `method`, `chunk_size` 32-8192 (default 512, **characters**, PQ-06/PQ-19), `overlap` ≥0 and **< chunk_size** (default 50), plus strategy params
    - unknown method gives `UnknownChunkingMethod`, mapped to 400
  - `registry.py`: the one name set for every caller: `fixed, sentence, paragraph, recursive, heading_based, code_aware, sentence_window, semantic, contextual`. PQ-07: `fixed` is kept; `agentic` is dropped. Each entry has metadata: `size_controlled`, `needs_embedder`, `needs_llm`, `params`.
  - `text_utils.py`: sentence splitter (regex; handles abbreviations, decimals, initials, URLs; no spaCy) returning spans.
  - `fixed.py`: always advances by ≥1 char.
  - `sentence.py`: packs sentences to the size; a long sentence is hard-split; overlap snaps to a word boundary.
  - `paragraph.py`: oversized paragraphs are split with recursive.
  - `recursive.py`: separators `\n\n`, `\n`, `. `, ` `, `""`. Offsets come from positions in the source, never from re-searching. Overlap applies at every join.
  - `tests/unit/chunking/test_invariants.py` (hypothesis + fixture texts) runs over **every registered strategy** (later phases' strategies join automatically). It checks:
    - the slice invariant
    - 0 ≤ start < end ≤ len
    - strictly increasing starts
    - no empty or whitespace-only chunks
    - deterministic output
    - size ≤ chunk_size for size-controlled strategies
    - every non-whitespace char is covered
    - completion within 2 s for 200 KB of input
- **Files:** chunking/{base,registry,text_utils,fixed,sentence,paragraph,recursive}.py, tests/unit/chunking/{test_invariants,test_basic_chunkers}.py.
- **Acceptance:**
  - `B: uv run pytest tests/unit/chunking -q`
  - an explicit test: `overlap >= chunk_size` raises a validation error, and `overlap=chunk_size-1` terminates
- **Depends on:** P00.

### P08: Structural, semantic and contextual chunkers; preview endpoint
- **Features:** F-CHK-07, F-CHK-08, F-CHK-09, F-CHK-10, F-CHK-11, F-CHK-12.
- **Spec:**
  - 892-949 (s3)
  - 4504-4536 (s10)
  - 4216-4217 (9.1 contextual and semantic)
  - RESEARCH.md §3 bullet "Contextual retrieval"
- **Build:**
  - `heading_based.py`: Markdown `#` and setext headings, plus PDF headings from metadata when given. Sections over `chunk_size` are sub-split with recursive. Metadata `heading_path` (list).
  - `code_aware.py`: fenced blocks, Python and JS top-level `def`/`class`/`function` boundaries; oversized blocks are split by lines.
  - `sentence_window.py`: window default 3 sentences, overlap < window (validated); metadata `window_sentences`.
  - `semantic.py`: sentence embeddings through the injected embedder; breakpoints where the cosine distance is above the percentile threshold (default 90); `min_chunk_size`; **max = chunk_size enforced**.
  - `contextual.py`:
    - wraps a base strategy (default recursive)
    - per chunk computes `metadata.context` (≤ 100 tokens) and `metadata.embed_text = context + "\n\n" + text`; `text` keeps the source-slice invariant
    - with a real LLM: task `contextualize_chunk`, document truncated to `RETRIVEX_CONTEXTUAL_MAX_DOC_CHARS=24000`, cached per (doc sha, chunk span, model), cost accumulated
    - with `fake`: deterministic `"Document: <title>. Section: <heading path>. <first sentence of the section>"`, `metadata.context_source="deterministic"`
    - add the FakeLLM handler
  - Chunkers needing an embedder or LLM receive them through a `ChunkingContext` argument; the registry signature stays uniform.
  - `api/preview.py`: `POST /api/v1/preview/chunking {text (≤200k chars), config}` returns `{chunks, metrics:{count, avg_size, min, max, coverage}}`. Validation errors give 400 or 422. The route is rate-limited when the strategy needs an LLM.
- **Files:** chunking/{heading_based,code_aware,sentence_window,semantic,contextual}.py, providers/llm/fake.py (modify), api/preview.py, main.py (router), tests/unit/chunking/test_structural_chunkers.py, tests/integration/test_preview.py.
- **Acceptance:**
  - `B: uv run pytest tests/unit/chunking -q`; the invariant suite now covers 9 strategies
  - `make test-int`
- **Depends on:** P04, P07.

### P09: Chunk persistence, embedding job, per-dimension vector storage, chunk browsing
- **Features:** F-CHK-02, F-CHK-14, F-CHK-15, F-EMB-05, F-EMB-07, F-EMB-08.
- **Spec:**
  - 832-850, 962-978, 1015-1020, 1028-1043 (s3)
  - 4474-4481, 4543-4554, 4582-4587, 4594-4605 (s10)
  - 3231-3249 (Chunk entity)
  - 3594-3601
  - 4209 (per-model dims)
- **Build:**
  - Migration 0005:
    - `chunks`: the spec fields minus `embedding`, plus `project_id` (denormalised for scoping), `config_hash`, `start_char`, `end_char`, `metadata`, `embed_text`. `tsv` is `GENERATED ALWAYS AS (to_tsvector('english', coalesce(embed_text,text))) STORED` with a GIN index. `parent_chunk_id` is `ON DELETE SET NULL`.
    - `chunk_embeddings(chunk_id FK cascade, model_id, dim, embedding vector)`, PK `(chunk_id, model_id)`.
    - Partial HNSW indexes `USING hnsw ((embedding::vector(N)) vector_cosine_ops) WHERE dim = N` for N in 384, 768, 1024, 1536. 3072 uses exact scan (pgvector HNSW limit is 2000 dims); this is documented.
  - The project setting `corpus_config.embedding_model` (default `retrivex-hash-384`) and the chunking config are stored on the project.
  - `services/chunking_service.py`: job `project.chunk {config, force}`.
    - Per document, if `config_hash` is unchanged and not `force`, skip. This unifies the two semantics in spec F-CHK-02 and F-PRJ-07.
    - Otherwise replace the chunks with one bulk insert.
    - Then embed.
    - Per-file statuses go to the job result.
  - `services/embedding_service.py`: embeds the project's chunks that are missing for the model, in batches (provider batch size). On failure: retry, then record per-chunk failures in the job result (never silently skip).
  - Endpoints:
    - `POST /projects/{id}/chunk` returns 202 `{job_id}`
    - `GET /projects/{id}/chunk-status` returns `{total_chunks, embedded_chunks, is_complete: total>0 and embedded==total}`
    - `GET /projects/{id}/chunks` (page, per_page ≤200)
    - `GET /documents/{id}/chunks`
    - `GET /chunks/{id}`
    - `POST /projects/{id}/chunks/similar {text | vector, limit}` (vector length checked against the model dim; 422 otherwise)
    - `GET /embeddings/models`, `GET /embeddings/models/{id}`, `POST /embeddings/recommend {doc_type}`, `POST /embeddings/compare {model_ids}` (404 lists the unknown ids)
- **Files:** db/models/chunk.py, migration 0005, services/{chunking_service,embedding_service}.py, api/{chunks,embeddings}.py, schemas/chunks.py, tests/integration/{test_chunk_run,test_embeddings_api}.py.
- **Acceptance:** `make test-int`. Tests cover:
  - chunk a 3-document project with the hash embedder; all chunks are embedded; `is_complete` is true
  - a re-run without force skips
  - a 768-d model stores alongside 384-d
  - the similarity search returns the expected top chunk
  - a wrong vector length gives 422
- **Depends on:** P06, P08.

### P10: Retrieval core over a shared SearchBackend (Postgres and in-memory)
- **Features:** F-RET-01, F-RET-02, F-RET-03, F-RET-04, F-RET-05, F-RET-09, F-RET-17.
- **Spec:**
  - 1112-1207, 1261-1277, 1379-1386 (s3)
  - 4639-4672, 4689-4693, 4733-4738 (s10)
  - 3682-3685
  - 6369-6437 (A.2 constants, strategy keys)
  - 4230, 4234, 4240 (9.2 scoping, prefilter, score contract)
- **Build:**
  - `retrieval/base.py`:
    - `RetrievedChunk(chunk_id, document_id, text, start_char, end_char, metadata, score, scores: dict[str,float], rank, stage)`
    - `RetrievalRequest(query, query_vector, top_k=5, fetch_k=20, alpha=0.7, mmr_lambda=0.5, filters)`
    - `SearchBackend` protocol: `vector_search(vec, k, filters)`, `keyword_search(query, k, filters)`, `get_chunks(ids)`, `neighbors(chunk_id, before, after)`
  - `pg_backend.py`:
    - **always scoped by project_id**
    - vector search casts to `vector(dim)` to hit the partial index
    - keyword search uses `websearch_to_tsquery('english', :q)` (handles punctuation) and `ts_rank_cd`
    - metadata filters are applied **before** ranking (JSONB containment on `metadata`, document_id, file_type)
  - `memory_backend.py`: numpy cosine + an own BM25 (k1=1.2, b=0.75) over the same chunk objects. Used by the benchmark and the exported app.
  - `strategies.py`:
    - `semantic`
    - `keyword`
    - `hybrid`: min-max normalise each leg, `alpha*v + (1-alpha)*k`; a leg whose scores are all equal normalises to 1
    - `mmr`: zero-norm safe, over fetch_k
    - `parent_document`: **decision**: small-to-big. Search, then expand each hit to a parent window by merging neighbours in the same document up to `parent_size=2000` chars; de-duplicate overlapping parents.
    - `metadata_filter`
    - All strategies are written only against `SearchBackend`.
  - `registry.py`: name to strategy plus metadata. All 17 spec keys are listed. The 8 deferred ones (L1) are `available:false` with a reason, and requesting them gives 400 `strategy_unavailable`.
  - Shared contract tests run on both backends via a parametrised fixture.
- **Files:** retrieval/{base,pg_backend,memory_backend,strategies,registry}.py, tests/unit/test_retrieval_memory.py, tests/integration/test_retrieval_pg.py, tests/retrieval_contract.py (shared cases).
- **Acceptance:** `B: uv run pytest tests/unit/test_retrieval_memory.py` and `make test-int`. Tests cover:
  - every available strategy returns non-empty, correctly ranked results on the fixture corpus, on both backends
  - a query with punctuation and quotes does not error
  - project B's chunks never appear in project A's results
  - the metadata filter still returns top_k
- **Depends on:** P09.

### P11: Sentence-window and ensemble retrievers, query augmentation, query endpoints, tracing
- **Features:** F-RET-06, F-RET-11, F-QRY-01, F-QRY-02, F-QRY-05, F-QRY-06, F-QRY-07, X-TRC-01.
- **Spec:**
  - 1208-1226, 1293-1309, 1584-1610, 1650-1698 (s3)
  - 4673-4677, 4700-4704, 4813-4823, 4835-4851 (s10)
  - 4228, 4239 (typed failure, cache key)
  - 4191 (tracing)
- **Build:**
  - `retrieval/sentence_window.py`: retriever (distinct from the chunker, per the B conflicts note). It expands each hit by ±`window` sentences using the document's extracted text.
  - `retrieval/ensemble.py`: RRF (k=60) over child strategies, run **sequentially** against the session, with chunk-id keys.
  - `retrieval/augment.py`:
    - `multi_query` (n variants 1-5, default 3; variants retrieved and fused with RRF), `hyde`, `expansion`
    - each returns `AugmentationResult(status ok|failed, queries, error, source llm|fake)`; on failure the original query is used and the failure is **reported**, never replaced by the prompt text
    - TTL cache keyed by (task, model, params, query)
    - FakeLLM handlers: rule-based variants and keyword expansion
  - `retrieval/trace.py`: `Trace` context manager collecting stages `{name, started, ms, provider, model, tokens, cost_usd, status, detail}`.
  - `services/query_service.py`: resolve the project's embedding model, embed the query, augment, run the strategy, trace.
  - Endpoints:
    - `POST /projects/{id}/query {query, method, top_k, alpha, mmr_lambda, fetch_k, augmentation, variants, filters}` returns `{results, trace, augmentation}`
    - `POST /projects/{id}/query/enriched` adds latency, score stats and index coverage (honours augmentation and every method)
    - Rate-limited.
- **Files:** retrieval/{sentence_window,ensemble,augment,trace}.py, providers/llm/fake.py (modify), services/query_service.py, api/query.py, tests/unit/test_augment.py, tests/integration/test_query_api.py.
- **Acceptance:** unit + `make test-int`. Tests cover:
  - every available method via the API returns results
  - an LLM failure (respx 500) gives `augmentation.status=="failed"` and the results still come from the original query
  - the trace contains embed, augment and retrieve stages
- **Depends on:** P10.

### P12: Rerankers
- **Features:** F-RRK-01, F-RRK-02, F-RRK-03, F-RRK-05, F-RRK-06, F-RRK-07, F-RRK-08, F-RRK-10, F-RRK-11, F-RRK-12, F-RRK-13.
- **Spec:**
  - 1391-1438, 1451-1513, 1529-1581 (s3)
  - 4739-4756, 4763-4785, 4792-4812 (s10)
  - 3629-3655
  - 6438-6454 (provider defaults)
  - 4235 (9.2 upgrades)
- **Build:**
  - `rerank/base.py`: `Reranker.rerank(query, items: list[RetrievedChunk], top_k) -> RerankResult(items, status, implementation, error)`. Scores go to `scores["rerank"]` and `rank` is rewritten. Failure is typed (`RerankerUnavailable`, `RerankerFailed`); **never fake positional scores**.
  - `simple.py`: `rrf` (k=60), `lost_in_middle`, `diversity` (MMR on embeddings, λ=0.7), `contextual` (wrapper prepending title and heading metadata before delegating).
  - `bm25.py`: reranker name `bm25`, plus alias `flashrank` with `implementation:"bm25"` reported. Maps results by index, not by text.
  - `cross_encoder.py`: sentence-transformers `CrossEncoder`, default `cross-encoder/ms-marco-MiniLM-L-12-v2`; `model` option includes `BAAI/bge-reranker-base` (RRK-05). Without the extra it is `RerankerUnavailable`.
  - `llm.py`:
    - `llm_pointwise`: 0-10 scores, bounded concurrency 5; a per-doc failure is marked `status:"partial"`, not 0.0
    - `llm_listwise`: window 10, step 5
    - FakeLLM handlers: token-overlap scoring and sorting
  - `cascade.py`: default `bm25` keep 20, then `llm_pointwise` keep 5. Stages are configurable.
  - `registry.py`, plus `GET /rerank/methods`.
  - `POST /api/v1/rerank {query, documents:[{id?,text,metadata?}], method, model?, top_k, parameters}` with a validated schema and `extra="forbid"` parameters (fixes the kwargs collision).
- **Files:** rerank/{base,simple,bm25,cross_encoder,llm,cascade,registry}.py, api/rerank.py, tests/unit/test_rerankers.py, tests/integration/test_rerank_api.py.
- **Acceptance:** unit + int. Tests cover:
  - every available method reorders a fixed case as expected
  - `cross_encoder` without the extra gives 400 `reranker_unavailable` (and a `local_models`-marked test with the extra)
  - pointwise with a failing LLM gives `status partial`
- **Depends on:** P11.

### P13: Answer generation, pipeline-test endpoint, LLM judges
- **Features:** F-QRY-03, F-EVL-11, F-PRJ-05.
- **Spec:**
  - 1611-1628, 1878-1884, 486-499 (s3)
  - 4824-4829, 4960-4964, 4326-4333 (s10)
  - 6754 (PQ-21 prompts)
- **Build:**
  - `generation/prompts.py`: every prompt template as a constant.
  - `docs/prompts.md` holds the same text verbatim (PQ-21). A test checks that they match.
  - `generation/answer.py`: numbered context `[1]..[n]`; the answer cites `[n]`; the result returns `citations`.
  - `generation/judge.py`: `{relevance, faithfulness, completeness: 1-5, verdict, reasoning}` via `complete_json`. Invalid output: retry, then `status:"judge_failed"` (no placeholder verdict). Fake handler: overlap-based scores.
  - `services/pipeline_test.py`: retrieve, rerank, generate, judge, with the trace and total cost.
  - Endpoints:
    - `POST /projects/{id}/pipeline-test {query, config:{retrieval, rerank, generation}}`
    - `POST /projects/{id}/chunk-judge {query, chunk_ids|chunks}`: 400 on empty input; chunk text is passed as delimited data, not interpolated into instructions
    - Both rate-limited.
- **Files:** generation/{prompts,answer,judge}.py, providers/llm/fake.py (modify), services/pipeline_test.py, api/query.py (modify), api/projects.py (modify), docs/prompts.md, tests/unit/test_generation.py, tests/integration/test_pipeline_test_api.py.
- **Acceptance:** unit + int. Tests cover:
  - the answer contains at least one valid citation index
  - the judge-failure path returns `judge_failed`
  - an empty query gives 422
  - `test_prompts_doc_in_sync` passes
- **Depends on:** P12.

### P14: Evaluation metrics, endpoints, chunk quality
- **Features:** F-EVL-01, F-EVL-02, F-EVL-03, F-EVL-04, F-EVL-05, F-EVL-06, F-EVL-07, F-EVL-08.
- **Spec:**
  - 1799-1862 (s3)
  - 4906-4948 (s10)
  - 6463-6475 (metric catalogue)
  - 4237 (9.2 ground truth)
- **Build:**
  - `evaluation/schemas.py`: `MetricResult(name, value: float|None, status ok|skipped|error, reason)`. There is no silent 0.0.
  - `metrics.py`:
    - `faithfulness`: claims from LLM task `extract_claims` (fake handler = sentence split), each checked for support (fake = overlap ≥0.5); **an empty answer is skipped, not 1.0**
    - `answer_relevancy`: embedding cosine clamped to 0-1
    - `context_precision`: average precision, named as such
    - `context_recall`: requires ground truth, else `skipped`; the endpoint returns 422 if it was explicitly requested without ground truth
    - `hit_rate@k`, `mrr` (also `mrr@k`), and new `ndcg@k` and `recall@k`
    - one documented label rule: relevance labels are bools; ints >0 count as true
  - `chunk_quality.py`: coherence, boundary and size scores per chunk, plus the mean.
  - Endpoints:
    - `POST /evaluate/run`
    - `POST /evaluate/run/batch`: per-item results plus an aggregate that ignores skipped values and reports counts
    - `POST /evaluate/chunk-quality`
    - `GET /evaluate/metrics`
- **Files:** evaluation/{schemas,metrics,chunk_quality}.py, providers/llm/fake.py (modify), api/evaluate.py, tests/unit/{test_metrics,test_chunk_quality}.py, tests/integration/test_evaluate_api.py.
- **Acceptance:** unit tests with hand-computed worked examples for AP, MRR, nDCG and hit@k; an error path gives `status:"error"`; int tests.
- **Depends on:** P13.

### P15: Cost estimation
- **Features:** F-CST-01, F-CST-02, F-CST-03, F-CST-04, F-CST-05.
- **Spec:**
  - 1889-1928 (s3)
  - 4965-4989 (s10)
  - 6455-6462 (pricing)
  - 4236, 6756 (PQ-23)
- **Build:**
  - `cost/pricing.py`: one dated table (`PRICES_AS_OF="2026-12-01"`, `verified=False` flag shown in responses), covering embedding and LLM models from the catalogue. Local, hash and fake models cost 0. **An unknown model gives 422**, never zero.
  - `estimate.py`:
    - `ingestion(doc_chars, chunk_size, overlap, embedding_model, contextual, llm_model)`: chunk count from stride, tokens ≈ chars/4 (documented)
    - `query(top_k, avg_chunk_tokens, embedding_model, rerank, augmentation, llm_model, queries_per_month)`, plus monthly projections
    - `compare(configs)`
    - `pipeline_graph_cost(graph, volume)`: uses the price tables; replaces the fixed heuristic of F-CST-05; P24 calls it
  - Endpoints: `POST /cost/estimate-ingestion`, `POST /cost/estimate-query`, `POST /cost/compare`, `GET /cost/pricing` (public).
- **Files:** cost/{pricing,estimate}.py, api/cost.py, tests/unit/test_cost.py, tests/integration/test_cost_api.py.
- **Acceptance:** unit tests with worked numbers; an unknown model gives 422.
- **Depends on:** P04.

### P16: Sample corpus, golden set, datasets API, synthetic generator, sample queries
- **Features:** X-BEN-01, X-BEN-02, F-PRJ-03 (plus the TestDataset entity).
- **Spec:**
  - 451-462, 4312-4317
  - 3275-3284 (TestDataset)
  - 4194 (9.0 sample corpus)
  - RESEARCH.md §4 items 1 and 5
- **Build:**
  - `samples/corpus/`: about 10 **original** documents (written by the builder, no copied text), 15-40 KB of text in total, in 4 groups tagged in `samples/corpus/manifest.json`:
    - `technical`: an "Acme Vector Store" user guide in Markdown with headings; an API reference in Markdown with code fences
    - `code`: `retry_utils.py`, `rate_limiter.ts`
    - `policy`: a numbered "Data Retention Policy" in legal style, plus a DOCX version of an onboarding handbook
    - `support`: FAQ txt; release notes; a PDF incident report with a table
  - PDF and DOCX are generated by extending `scripts/make_fixtures.py`.
  - `samples/golden/acme.jsonl`: ≥ 60 items `{id, group, question, answer, evidence:[exact quote ≥ 25 chars], doc, source:"curated"}`. Include all of these: lookup, multi-sentence, table, code, cross-section, and 5 unanswerable items with an empty evidence list.
  - `bench/golden.py`:
    - load, resolve evidence to `spans` in the **extracted** text, using whitespace-normalised matching with an offset map
    - `is_relevant(chunk, spans)` is true when the overlap with any span is ≥ 50% of that span's length (documented)
  - `bench/synth.py`: synthetic QA.
    - Offline: deterministic sentence selection (informative sentences by length and entity density) and template questions, `source:"synthetic"`.
    - With an LLM: task `synth_qa`, validated, and evidence re-checked against the text.
  - Migration 0006: `test_datasets(owner_id, project_id null, name, description, items JSON, source)`.
  - Endpoints:
    - dataset CRUD
    - `POST /datasets/import` (JSONL)
    - `POST /projects/{id}/datasets/synthesize {n}` (job)
    - `GET /projects/{id}/sample-queries`: up to 8, from the profile, content and doc type (F-PRJ-03)
- **Files:** scripts/make_fixtures.py (modify), samples/corpus/manifest.json, bench/{golden,synth}.py, db/models/dataset.py, migration 0006, api/datasets.py, services/sample_queries.py, tests/unit/{test_golden,test_synth}.py, tests/integration/test_datasets_api.py. The corpus and golden files are data and are not counted.
- **Acceptance:**
  - `B: uv run pytest tests/unit/test_golden.py`: **every** evidence quote resolves in the extracted text of its doc
  - synth is deterministic
  - int tests
- **Depends on:** P06, P09.

### P17: Benchmark sweep harness and CLI (offline)
- **Features:** X-BEN-03, F-EVL-10 (replaced by a real harness).
- **Spec:**
  - 1872-1877, 4955-4959
  - RESEARCH.md §4 item 1 and §6 item 1
- **Build:**
  - `bench/config.py`: `SweepSpec` with these axes:
    - `chunkers`: list of ChunkConfig
    - `embedding_models`
    - `retrievers`: name + params
    - `rerankers`: name|none
    - `k_values` (1, 3, 5, 10)
    - `groups`
    - `seed`
  - Config id = a short hash plus a readable label.
  - `bench/sweep.py`:
    - extract the corpus once (`ingest` extractors)
    - per (chunker, model): chunk, embed (cache embeddings by `sha256(text)+model` in `bench/results/.cache/`, gitignored), build a `MemorySearchBackend`
    - per retriever × reranker × query: run through the **same** retrieval and rerank code as the API
    - metrics: hit@k, MRR@10, nDCG@10, recall@5, latency p50/p95, chunk count, avg chunk chars, estimated ingest cost and per-query cost (from P15)
    - unanswerable items are scored separately (top-1 score reported)
    - progress callback
  - `bench/report.py`:
    - `results.json` (schema_version 1; includes environment: providers, model ids, `llm_provider`, git sha, timestamp, golden source counts)
    - `results.md`: a table sorted by MRR, best per metric, Pareto front of MRR vs cost
  - `bench/cli.py` mounted into `retrivex bench`: `run --corpus samples/corpus --golden samples/golden/acme.jsonl --sweep bench/sweeps/default.json --out bench/results/default`.
  - `bench/sweeps/default.json`:
    - chunkers: fixed-512/50, recursive-512/50, recursive-1024/100, sentence-512, heading_based-1024, semantic-512 (6)
    - retrievers: semantic, keyword, hybrid α0.7, mmr (4)
    - rerankers: none, bm25, llm_pointwise (fake when offline) (3)
    - 72 configs
  - Commit the default results produced offline.
- **Files:** bench/{config,sweep,report,cli}.py, cli.py (modify), bench/sweeps/default.json, tests/unit/test_sweep.py (tiny 2×2×1 sweep on 2 docs: deterministic results, metric sanity), bench/results/default/{results.json,results.md} (generated).
- **Acceptance:**
  - `B: uv run pytest tests/unit/test_sweep.py`
  - `B: uv run retrivex bench run --sweep ../bench/sweeps/default.json --out ../bench/results/default` finishes in < 5 min offline and writes both files
  - two runs give identical metrics (excluding latency)
- **Depends on:** P14, P15, P16.

### P18: Evaluation runs and benchmark runs in the DB (API + jobs)
- **Features:** F-EVL-09, X-BEN-03 (API side).
- **Spec:**
  - 1863-1871, 4949-4954
  - 3285-3317 (Evaluation, EvaluationResult)
  - 4231
- **Build:**
  - Migration 0007: `evaluations` (spec fields + owner_id, project_id, dataset_id, `config JSON`, `kind: evaluation|benchmark`, progress), `evaluation_results` (spec fields + `relevant_ranks`, `metrics JSON`).
  - `evaluation/runner.py`: job `evaluation.run`.
    - For a project + dataset + pipeline config: run each item through the query service (pg backend) and optionally generation and judge.
    - Per-item `EvaluationResult`.
    - Aggregate via P14 metrics.
    - Statuses go pending → running → completed|failed. Progress and cost are recorded.
    - Supports `comparison_config` (a second config run on the same items, aggregated side by side).
  - Job `benchmark.run`: runs `bench.sweep` over the project's ready documents with a dataset; the results JSON is stored on the row.
  - Endpoints:
    - `POST /evaluations` (202 + job)
    - `GET /evaluations` (filters), `GET /evaluations/{id}`, `GET /evaluations/{id}/results` (paginated), `DELETE /evaluations/{id}`
    - `POST /projects/{id}/benchmarks`, `GET /projects/{id}/benchmarks`, `GET /benchmarks/{id}`
    - `GET /bench/summary`: latest committed `bench/results/default/results.json` (public, for the landing page)
- **Files:** db/models/evaluation.py, migration 0007, evaluation/runner.py, api/{evaluations,bench}.py, schemas/evaluations.py, tests/integration/{test_evaluation_runs,test_benchmark_runs}.py.
- **Acceptance:** `make test-int`. Tests cover:
  - an evaluation on the sample project reaches `completed` with N results
  - a deliberately failing config reaches `failed` with an error
  - a benchmark run stores results
- **Depends on:** P17.

### P19: Document analysis: signals, classification, decision tree, endpoints
- **Features:** F-ANL-02, F-ANL-03, F-ANL-04, F-ANL-05, F-SUG-01, F-SUG-02.
- **Spec:**
  - 2013-2172, 2559-2612 (s3)
  - 5025-5060, 5171-5185 (s10)
  - 6491-6552 (A.3 constants)
  - 6605-6629 (phrases, stop words, keyword lists, patterns)
  - 3688-3699
  - 4244-4254 (9.3)
- **Build:**
  - **One profiler** serves both ANL and SUG (9.3).
  - `analysis/signals.py`: the 20 signals with corrected regexes (whole-word matching; code patterns require line-start context; sentence split from `chunking/text_utils`; one heading rule).
  - `classify.py`:
    - one shared doc-type list
    - whole-word keyword tier plus a signal-based scorer
    - every produced type has a rule (fixes "support")
    - **decision**: the zero-shot NLI tier runs only with the `local` extra (`RETRIVEX_ENABLE_NLI`); it is off by default
  - `decision.py`: **the** chunking decision function, used by analysis, recommendation and suggestions. Inputs: signals + corpus size. Outputs: `{method (executable registry name), chunk_size, overlap, confidence, reasons, rule_id}`. Empty signals go to an explicit `insufficient_text` rule.
  - `service.py`:
    - per-file, corpus and project analysis
    - ZIP entries analysed individually (PQ-11)
    - all files failed gives `status:"failed"` (PQ-12)
    - the project's real size and budget are passed through
    - persists `project.analysis_result`
  - Endpoints:
    - `POST /analyze` (file)
    - `POST /analyze/corpus` (files[], zip allowed)
    - `POST /projects/{id}/analyze` (job for >5 docs, inline otherwise)
    - `POST /suggest/profile {text ≤ 500k chars}`
- **Files:** analysis/{signals,classify,decision,service}.py, api/{analyze,suggest}.py, tests/unit/{test_signals,test_decision}.py, tests/integration/test_analyze_api.py.
- **Acceptance:** unit tests on the sample corpus:
  - the PDF incident report is **not** classed code-heavy
  - `retry_utils.py` gets `code_aware`
  - the guide gets `heading_based`
  - every decision's method is in `chunking.registry`
  - int tests
- **Depends on:** P06, P08.

### P20: Recommendation engine and the single vocabulary endpoint
- **Features:** F-REC-01, F-REC-02, F-REC-03, F-REC-04, F-REC-05, F-REC-06, F-REC-07, F-REC-08, F-SUG-03, F-SUG-04, F-SUG-06.
- **Spec:**
  - 2220-2445, 2613-2666, 2684-2698 (s3)
  - 5071-5132, 5186-5203, 5210-5217 (s10)
  - 6553-6567, 6582-6604 (catalogues)
  - 4245-4253
- **Build:**
  - `recommend/vocabulary.py`: builds **one** vocabulary from the live registries: chunkers, retrievers (with availability), rerankers, augmentations, embedding models, node types (filled in by P24). Served at `GET /vocabulary`.
  - `stages.py`: chunking (calls `analysis.decision`), augmentations (parent-child, summary, formula, with strength), retrieval (base + ≤ 8 augmentations, budget-gated), reranking (cascade for large corpora, priority-based primary, lost-in-middle added), embedding (rules over budget, GPU, code, legal and size; only `available` models are chosen, with the next-best alternative).
  - `confidence.py`: margin-based. Each rule reports how far its signals passed their thresholds, mapped to 0-1. The scale is published in the response.
  - `why_not.py`: a why-not entry for **every** non-chosen technique in every stage, including embedding, with the signal values.
  - `engine.py`:
    - `recommend(profile|requirements, priority, budget, corpus_size) -> Recommendation{stages, confidence, summary, why_not, alternatives}`
    - the requirements-driven path (F-REC-08: doc type, query type, priority, budget, plus cost and latency estimates via P15) and the profile-driven path share the stage functions
  - Endpoints:
    - `POST /recommend`
    - `POST /projects/{id}/recommend` (persists into `analysis_result.recommendation`)
    - `POST /suggest/recommend` (primary + 2 alternatives ranked by profile relevance)
    - `GET /vocabulary`
- **Files:** recommend/{vocabulary,stages,confidence,why_not,engine}.py, api/recommend.py, api/suggest.py (modify), tests/unit/{test_recommend,test_vocabulary}.py, tests/integration/test_recommend_api.py.
- **Acceptance:** tests cover:
  - every emitted technique id exists in the vocabulary and is available
  - confidence is in [0,1] and increases with the signal margin
  - why_not covers all non-chosen techniques
  - the same profile gives the same recommendation through all three endpoints
- **Depends on:** P12, P15, P19.

### P21: LLM profiler, LLM selector, explanations, retrieval self-test
- **Features:** F-ANL-06, F-REC-09, F-SUG-05, F-PRJ-04.
- **Spec:**
  - 2173-2219, 2446-2482, 2667-2683, 463-485 (s3)
  - 5061-5070, 5133-5142, 5204-5209, 4318-4325 (s10)
  - 3700-3713
  - 4247, 4250
- **Build:**
  - `analysis/profiler_llm.py`: stratified sampling (per doc type, capped chars); pydantic schema with enum validation; retry; fallback to the heuristic profile; `source` flag.
  - `recommend/selector_llm.py`:
    - the LLM picks techniques per stage from the vocabulary
    - invalid names are **reported** in `rejected`, not dropped
    - minimum counts and the primary flag are enforced
    - fallback to `engine.recommend`
  - `recommend/explain.py`: prose explanation with `source: llm|rules` and a reason when rules are used.
  - `services/validate.py` (F-PRJ-04 self-test):
    - generate up to 10 synthetic questions (P16) from the project and run retrieval
    - grade with fixed thresholds (A ≥0.9 hit@5, B ≥0.75, C ≥0.5, D below)
    - zero tests gives `status:"insufficient_data"`
    - embedding errors are reported
  - FakeLLM handlers for the profile, selection and explanation tasks.
  - Endpoints:
    - `POST /projects/{id}/ai-analyze {model?}` (job; keeps history in `analysis_history`, re-runnable)
    - `POST /suggest/explain`
    - `POST /projects/{id}/validate` (job)
    - All rate-limited.
- **Files:** analysis/profiler_llm.py, recommend/{selector_llm,explain}.py, services/validate.py, providers/llm/fake.py (modify), api/{analyze,suggest,projects}.py (modify), tests/unit/test_llm_selectors.py, tests/integration/test_ai_analyze.py.
- **Acceptance:** tests cover:
  - invalid LLM JSON (respx) falls back with `source:"fallback"`
  - an invalid technique name appears in `rejected`
  - the validate job on the sample project returns a grade
  - an empty project gives `insufficient_data`
- **Depends on:** P16, P20.

### P22: Recommender calibration, contextual A/B, committed results
- **Features:** X-BEN-04, X-BEN-05 (also feeds F-REC-06).
- **Spec:**
  - 2343-2364 (REC-06)
  - RESEARCH.md §4 items 2-3 and §6 items 3 and 5
- **Build:**
  - `bench/calibrate.py`. Per corpus group:
    1. run analysis and recommendation on that group's docs
    2. map the recommendation to the nearest config in the sweep grid (chunker family + size bucket, retriever, reranker); record any mismatch
    3. run the sweep restricted to that group's golden items
    4. report the recommended config's rank by MRR@10, its regret (best − recommended MRR), and whether it is top-1 or top-3
    5. aggregate as "recommender picked the best config in N/M groups, top-3 in K/M"
  - `bench/sweeps/contextual_ab.json`: recursive-512 vs contextual(recursive-512) × {semantic, keyword, hybrid} × {none, bm25}. The report compares failure rate@20 (1 − recall@20) against Anthropic's published 49%/67% reductions, and states that offline context is deterministic (title + heading path), not an LLM.
  - CLI: `retrivex bench calibrate`, `retrivex bench ab`.
  - `recommend/confidence.py` (modify): an optional measured prior from `bench/results/calibration/results.json`. The response adds `measured: {rank, regret}` when available.
  - Commit `bench/results/{calibration,contextual_ab}/`.
  - `docs/benchmark-report.md`: auto-generated tables plus honest caveats: hash embedder, fake LLM, curated (agent-written) golden labels, small corpus.
- **Files:** bench/calibrate.py, bench/cli.py (modify), bench/sweeps/contextual_ab.json, recommend/confidence.py (modify), bench/report.py (modify), tests/unit/test_calibrate.py, docs/benchmark-report.md, plus the generated results.
- **Acceptance:**
  - `B: uv run pytest tests/unit/test_calibrate.py`
  - `uv run retrivex bench calibrate --out ../bench/results/calibration` and `uv run retrivex bench ab --out ../bench/results/contextual_ab` both succeed offline
  - `docs/benchmark-report.md` has numbers, not placeholders
- **Depends on:** P17, P21.

### P23: Strategy guide
- **Features:** F-GDE-01, F-GDE-02, F-GDE-03, F-GDE-04.
- **Spec:**
  - 2483-2558 (s3)
  - 5143-5170 (s10)
  - 6568-6581 (catalogue)
  - 6769 (18 vs 17 retrieval conflict)
- **Build:**
  - `guide/catalogue.json`: 39 entries (8 chunking, 18 retrieval, 13 reranking). Each entry has:
    - id (= vocabulary id), name, category, summary, guidance
    - complexity, latency, cost and accuracy tiers
    - requires_llm, requires_gpu
    - use_when / avoid_when lists, best_for, tradeoffs, pairs_with, pro_tip, example_config, decision_factors
    - `available` + `unavailable_reason`
  - Retrieval: the 17 registry keys + `keyword` = 18 (resolves 6769). Reranking: the 13 RRK entries.
  - `decision_trees.json`: chunking, retrieval and reranking trees; each leaf is a vocabulary id.
  - `guide/service.py`: list with category filter, free-text search over name, summary and guidance, filters on complexity, latency, cost, accuracy, requires_llm and requires_gpu; detail; pairs; compare 2-3 (400 otherwise).
  - Endpoints under `/guide/*` (public GETs).
- **Files:** guide/{catalogue.json,decision_trees.json,service.py}, api/guide.py, tests/unit/test_guide.py, tests/integration/test_guide_api.py.
- **Acceptance:** tests cover:
  - counts are 8/18/13
  - every vocabulary technique id has a guide entry (fixes F-UI-26)
  - every decision-tree leaf is a valid id
  - search "table" finds relevant entries
  - compare with 4 ids gives 400
- **Depends on:** P20.

### P24: Pipeline definition: graph schema, validation, CRUD, versions
- **Features:** F-PRJ-06, F-PIP-08 (as validation), F-CST-05 (wired).
- **Spec:**
  - 500-516, 1775-1779 (s3)
  - 4334-4341, 4891-4894 (s10)
  - 3250-3274, 3318-3331 (entities)
  - 6485-6488 (node types)
  - 6740 (PQ-04)
  - 4271 (9.4 graph validation)
- **Build:**
  - **Node vocabulary (PQ-04)**: `source`, `chunker`, `embedder`, `vector_store`, `retriever`, `reranker`, `generator`. Same 7 types in the palette, the executor and export.
  - `pipeline/schema.py`: pydantic discriminated union per node type with typed `config` (technique list + primary for chunker, retriever and reranker; matches UI-42) and edges.
  - `pipeline/validate.py`:
    - allowed-edge table, served at `GET /pipelines/rules`
    - no cycles
    - exactly one reachable `source`
    - a complete path source → chunker → embedder → (vector_store) → retriever → (reranker) → generator
    - required settings
    - technique ids in the vocabulary and available
    - embedding dim compatible with storage
    - `project_id` required to run
    - returns `{valid, errors[{node_id, code, message}], warnings, health: green|yellow|red, estimated_cost}` (cost from P15)
  - Migration 0008: `pipelines` (+owner_id), `pipeline_versions` (unique (pipeline_id, version_number)), `pipeline_runs` (job_id, version, status, node_states JSON, input, output), `execution_logs`.
  - Endpoints:
    - CRUD under `/pipelines` (paginated, owner-scoped)
    - PATCH writes a new version (n+1)
    - `GET /pipelines/{id}/versions`
    - `POST /pipelines/validate`
    - `GET /pipelines/rules`
  - Register node types into `GET /vocabulary`.
- **Files:** pipeline/{schema,validate}.py, db/models/pipeline.py, migration 0008, api/pipelines.py, recommend/vocabulary.py (modify), tests/unit/test_pipeline_validate.py, tests/integration/test_pipelines_crud.py.
- **Acceptance:** tests cover:
  - a cycle is rejected
  - an unknown node type gives an error (not a placeholder)
  - a missing generator gives an error
  - PATCH twice gives versions 1, 2, 3
  - another owner's pipeline gives 404
- **Depends on:** P15, P20.

### P25: Pipeline execution engine
- **Features:** F-PIP-01, F-PIP-02, F-PIP-03, F-PIP-04, F-PIP-05, F-PIP-06, F-PIP-07, F-PIP-09, F-PIP-10, F-PRJ-07, F-PRJ-08, F-PRJ-09, F-CHK-16.
- **Spec:**
  - 517-587, 979-984, 1703-1774, 1780-1794 (s3)
  - 4342-4365, 4555-4559, 4852-4905 (s10)
  - 4227, 4232 (9.2 data flow, async runs)
- **Build:**
  - `pipeline/nodes.py`: executors, with data flowing through a typed `RunContext`.
    - `source`: the project's ready documents, or an uploaded document id. **Never a filesystem path from the request** (fixes 8.0 #13).
    - `chunker`: calls `chunking_service` "ensure" with node size and overlap (fixes CHK-16).
    - `embedder`: ensures embeddings for the node's model and passes the model id downstream.
    - `vector_store`: no-op that records the pgvector config.
    - `retriever`: query from the run input; the embedding model from upstream.
    - `reranker`: same query resolution.
    - `generator`: answer + citations.
  - `pipeline/runner.py`:
    - topological waves; each node starts when **its own** parents finish
    - bounded concurrency for model nodes
    - **independent branches continue after a failure**; per-node `{status, error, ms, output_summary}`
    - checkpoint after each node into `pipeline_runs.node_states`; resume skips completed nodes
    - events via `jobs.set_progress`
  - `services/pipeline_service.py`:
    - run as job `pipeline.run`
    - single-step run of one node (JSON + SSE stream)
    - stateless `POST /pipeline/execute {nodes, edges, config, project_id}`, validated, with the envelope
  - Endpoints:
    - `POST /pipelines/{id}/runs {query, project_id}` (202 job)
    - `GET /pipelines/{id}/runs`, `GET /pipelines/{id}/runs/{run_id}`
    - `POST /pipelines/{id}/runs/{run_id}/resume`
    - `POST /pipelines/{id}/nodes/{node_id}/run`
    - `POST /pipeline/execute`
- **Files:** pipeline/{nodes,runner}.py, services/pipeline_service.py, api/pipelines.py (modify), tests/unit/test_runner.py, tests/integration/test_pipeline_runs.py.
- **Acceptance:** `make test-int`. Tests cover:
  - the sample-corpus pipeline with each available retriever returns **non-empty** retrieval and an answer with citations (8.0 #2)
  - with a failing reranker, the sibling branch still completes and the run status is `failed` with per-node errors
  - resume after a forced failure skips completed nodes
  - a node's chunk size and overlap reach the stored chunks
- **Depends on:** P24, P13.

### P26: Presets
- **Features:** F-PRE-01, F-PRE-02, F-PRE-03, F-PRE-04, F-PRE-05.
- **Spec:**
  - 1044-1105 (s3)
  - 4606-4636 (s10)
  - 3332-3348
  - 6330-6348 (B.4)
  - 4218-4219
- **Build:**
  - `presets/builtin/*.json`: 10 presets matching the B.4 names and categories; every technique and model is in the vocabulary and storable (fixes PRE-05).
  - Migration 0009: `presets` (+ `builtin_key`, `builtin_version`, owner_id null for builtins) and the FK `pipelines.preset_id ON DELETE SET NULL`.
  - `presets/service.py`: seed at startup and via `retrivex seed-presets`. Insert missing builtins; update a builtin only when its file version is newer **and** it has not been edited by an admin (`edited` flag).
  - `presets/graph.py`: preset → validated 7-node graph; augmentation becomes a retriever option; every preset option is interpreted, or rejected at load time by a test.
  - Endpoints:
    - `GET /presets?category`
    - `GET /presets/{id}` (respects is_public / owner)
    - `POST /presets/{id}/apply {pipeline_name?, project_id?, config_override?}` creates a draft pipeline (valid UUID; 404 otherwise); "default" resolves to the builtin key `balanced-qa`
    - `POST /presets/initialize` (admin only)
- **Files:** presets/{service,graph}.py, presets/builtin/ (data), db/models/preset.py, migration 0009, api/presets.py, main.py (modify lifespan), tests/unit/test_presets.py, tests/integration/test_presets_api.py.
- **Acceptance:** tests cover:
  - all 10 presets produce graphs that pass `validate`
  - applying a preset gives a pipeline that runs (int)
  - an admin edit survives re-seeding
- **Depends on:** P25.

### P27: Code export
- **Features:** F-EXP-01, F-EXP-02, F-EXP-03, F-EXP-04, F-EXP-05.
- **Spec:**
  - 1933-1978 (s3)
  - 4990-5014 (s10)
  - 6476-6484
  - 3674-3681
  - 4229, 4238
  - 6757 (PQ-24: Python only)
- **Build:**
  - `export/generator.py`: validated pipeline → file map. It **vendors the real chunker sources** (`chunking/base.py`, `text_utils.py`, the chosen strategy modules) and `retrieval/memory_backend.py` + `strategies.py`, so the generated app uses the same tested code.
  - Templates (Jinja2, values escaped with `tojson`):
    - `app.py`: Typer CLI with `ingest <path>`, `query "<q>"`, `serve` (FastAPI)
    - `providers.py`: only the providers the pipeline uses, with clients constructed once
    - `store.py`: a JSON/npz persisted memory index
    - `requirements.txt`, `Dockerfile`, `compose.yaml`, `.env.example`, `README.md`
  - Endpoints:
    - `POST /pipelines/{id}/export` returns `{files:{path:content}}`
    - `POST /pipelines/{id}/export.zip`
    - `POST /pipelines/{id}/export/docker` (the docker subset)
- **Files:** export/generator.py, export/templates/{app.py.j2, providers.py.j2, store.py.j2, requirements.txt.j2, Dockerfile.j2, compose.yaml.j2, env.example.j2, README.md.j2}, api/export.py, tests/integration/test_export.py. The templates count as one unit.
- **Acceptance:**
  - `make test-int`: `test_export` writes the export to a tmp dir, `py_compile`s every `.py`, runs `python app.py ingest <samples/corpus subset>` then `python app.py query "..."` in a subprocess with the hash embedder and fake LLM, and gets a non-empty answer
  - if Docker is available, `docker compose -f <tmp>/compose.yaml config` exits 0 (skipped with a reason otherwise)
- **Depends on:** P26.

### P28: API contract and frontend foundation
- **Features:** X-CT-01, F-UI-01, F-UI-02, F-UI-03 (+ login and register pages).
- **Spec:**
  - 2701-2721 (s3)
  - 5220-5236 (s10)
  - 3471-3493 (screens)
  - 3752-3815 (UI integrations)
  - 4126-4139 (UI architecture weaknesses)
  - 6632-6728 (UI constants; skim)
  - 4187 (contract tests)
- **Build:**
  - `retrivex openapi > frontend/src/lib/api/openapi.json` (new CLI command).
  - `pnpm gen:api` (openapi-typescript) generates `schema.d.ts`.
  - `make contract` regenerates both and fails on `git diff --exit-code`; it is added to `make check`.
  - `src/lib/api/client.ts`: openapi-fetch with `baseUrl:"/api"`; errors normalised to a `ApiError{code,message,requestId}` that renders as a toast.
  - `src/app/api/[...path]/route.ts`: runtime proxy to `process.env.RETRIVEX_API_URL` (default `http://localhost:8000`). It streams bodies (SSE), forwards cookies, and fixes the spec's build-time API URL defect.
  - `src/lib/sse.ts` `useJobEvents(jobId)` hook.
  - Root layout:
    - QueryClientProvider, Toaster, global error boundary
    - nav on **every** page: Dashboard, Projects, Analyze, Pipelines, Benchmarks, Guide; user menu
  - `middleware.ts` redirects to `/login` without the session cookie.
  - Login and register pages; not-found page with "Go to dashboard" linking `/dashboard`.
  - Use Next's Geist font, plus a clean neutral design system defined in `globals.css` tokens.
- **Files:** backend/src/retrivex/cli.py (modify), frontend: src/lib/api/client.ts, src/app/api/[...path]/route.ts, src/lib/sse.ts, src/app/layout.tsx, src/components/nav.tsx, src/middleware.ts, src/app/(auth)/login/page.tsx, src/app/(auth)/register/page.tsx, src/app/not-found.tsx, src/lib/api/client.test.ts, Makefile (modify).
- **Acceptance:**
  - `F: pnpm typecheck && pnpm lint && pnpm test`
  - `make contract`
  - `F: pnpm build`
- **Depends on:** P27 (all backend routes exist; the contract is complete).

### P29: UI: dashboard, projects list, create-with-template, row actions, upload zone
- **Features:** F-UI-06, F-UI-07, F-UI-08, F-UI-09, F-UI-24.
- **Spec:**
  - 2736-2770, 2874-2882 (s3)
  - 5251-5280, 5373-5381 (s10)
  - 4273, 4277, 4288-4289
- **Build:**
  - Dashboard: active-only totals, recent projects sorted by `updated_at`, error state with retry.
  - Projects list: Active/Archived tabs (one query with a status param), cards.
  - Create modal: 6 templates. **Server-side**: the template id is sent and stored as `corpus_config.template`, with chunking defaults (backend `api/projects.py` modified to accept `template`).
  - Row actions: archive, unarchive, delete, **with confirmation dialogs**.
  - `UploadZone`: drag/drop, folder, ZIP listing (client lists entries via `fflate`), client size and type checks, re-picking the same file works, deselected entries are excluded.
- **Files:** src/app/dashboard/page.tsx, src/app/projects/page.tsx, src/components/projects/{project-card,create-project-dialog,confirm-dialog}.tsx, src/components/upload-zone.tsx, src/components/states.tsx (Loading, Empty, Error+retry), backend api/projects.py (modify) + test, frontend tests `*.test.tsx`.
- **Acceptance:** `make check` (vitest covers: the confirm dialog blocks delete; the upload zone rejects oversize files; the template is sent in the create payload); `make contract`.
- **Depends on:** P28.

### P30: UI: project detail
- **Features:** F-UI-10, F-UI-11, F-UI-12, F-UI-13, F-UI-14, F-UI-15, F-UI-16, F-UI-17, F-UI-19.
- **Spec:**
  - 2771-2833, 2839-2844 (s3)
  - 5281-5332, 5338-5343 (s10)
  - 4268-4269, 4278
- **Build:**
  - Header: archive and confirmed delete.
  - Upload panel: single, ZIP or folder routing; shows a per-file failed list; refetches in place, with no full reload.
  - File list: status badges pending/processing/ready/failed, error tooltip, reprocess, confirmed removal.
  - Chunk run panel: config, job progress via SSE.
  - Content profile card.
  - AI analysis: model select, re-run, history.
  - Recommendation diagram (stages, confidence, why-not expanders, measured badge). "Build pipeline" **creates the draft pipeline server-side** (`POST /pipelines` from the recommendation) and navigates to it.
  - Query panel: **all project docs**, the full strategy, augmentation and reranker lists from `/vocabulary`, results with scores and trace.
  - Corpus config display (nested settings).
  - Loading skeleton vs a real 404 vs an error with retry.
- **Files:** src/app/projects/[id]/page.tsx, src/components/project/{header,upload-panel,file-list,chunk-run-panel,profile-card,analysis-panel,recommendation-view,query-panel}.tsx, a test file.
- **Acceptance:** `make check`; vitest: the query panel lists all available methods from a mocked vocabulary; the 404 state differs from the error state.
- **Depends on:** P29.

### P31: UI: landing, analyze page, analysis overlay, save as project
- **Features:** F-UI-04, F-UI-05, F-UI-20, F-UI-21, F-UI-22, F-UI-23.
- **Spec:**
  - 2722-2735, 2845-2873 (s3)
  - 5237-5250, 5344-5372 (s10)
  - 4274, 4284
- **Build:**
  - Landing:
    - quick single-file analysis (upload → `/analyze` → overlay)
    - "Continue" opens the visualizer with the document id **in the URL**
    - stats section from `GET /bench/summary` (configs tested, golden size, best MRR, recommender calibration score), labelled with the run date and "offline hash embedder"
    - no hard-coded marketing numbers
  - Analyze page: multi-file, folder or ZIP (sent once, server extracts) → corpus result card (confidence formatted, never NaN; per-file error only on `failed`), save as project ("Analysis – <date>", uploads the files), build pipeline (server-side draft).
- **Files:** src/app/page.tsx, src/app/analyze/page.tsx, src/components/analysis/{analysis-overlay,corpus-result,bench-stats}.tsx, a test file.
- **Acceptance:** `make check`; vitest: a confidence of null renders "–"; the bench stats render from a fixture.
- **Depends on:** P30.

### P32: UI: strategy guide
- **Features:** F-UI-25, F-UI-26.
- **Spec:** 2883-2897 (s3); 5382-5396 (s10).
- **Build:**
  - Category tabs, search, filters (complexity, free-only, no-GPU, requires-LLM).
  - Compare mode (max 3; a 4th selection shows an inline message) with a comparison table.
  - Detail drawer: all fields, pairs links, copy example config, `available:false` notice. Reachable from builder nodes by id.
  - Error state with retry.
- **Files:** src/app/guide/page.tsx, src/components/guide/{strategy-card,strategy-drawer,compare-table,filters}.tsx, a test file.
- **Acceptance:** `make check`; vitest: selecting a 4th shows a message; search filters cards.
- **Depends on:** P28.

### P33: UI: chunk visualizer (text mode) and live preview
- **Features:** F-UI-27, F-UI-28, F-UI-30, F-UI-31, F-UI-32.
- **Spec:**
  - 2898-2913, 2921-2939 (s3)
  - 5397-5412, 5421-5440 (s10)
  - 4281, 4285
- **Build:**
  - `/visualizer?documentId=&method=&size=&overlap=&autorun=1`.
  - Text-mode renderer: the extracted text with coloured chunk spans; overlaps drawn as stripes. **Hover or click lists all chunks under the pointer.**
  - Config panel with every registry method, units labelled "characters", and validation (overlap < size).
  - Detail panel: text, offsets, metadata incl. `context` for contextual, copy.
  - Run uses the preview endpoint for documents ≤ 200k chars, else a project chunk job.
  - Live preview with debounce + AbortController + sequence number (no stale output); errors are shown inline.
  - "Build pipeline" creates a server-side draft with the document and chunk config attached to the source and chunker nodes.
- **Files:** src/app/visualizer/page.tsx, src/components/visualizer/{text-chunk-view,chunk-config-panel,chunk-detail,live-preview}.tsx, src/lib/chunk-layout.ts (+ test).
- **Acceptance:** `make check`; vitest on `chunk-layout` (overlap segments computed correctly; all chunks at an offset returned).
- **Depends on:** P30.

### P34: UI: pipeline builder canvas
- **Features:** F-UI-33, F-UI-36, F-UI-37, F-UI-38, F-UI-39, F-UI-40, F-UI-41, F-UI-42.
- **Spec:**
  - 2940-2946, 2960-2997 (s3)
  - 5441-5448, 5463-5504 (s10)
  - 4286-4287
- **Build:**
  - `/pipelines` list page; `/pipelines/[id]` builder shell (editable name, health badge, wizard button, save, run).
  - React Flow canvas with minimap, controls and fit view.
  - Palette: 7 node types in 4 categories, search; drag **and** click/Enter to add.
  - Connection rules come from `GET /pipelines/rules`; the client check uses the same data.
  - Zustand store with history: undo and redo cover add, delete, connect, **move (coalesced on drag end)** and **config edits (coalesced per 500 ms)**; clear with confirmation.
  - Node renderer: technique list, status ring, info button opening the guide drawer. Technique add, enable, primary and remove.
- **Files:** src/app/pipelines/page.tsx, src/app/pipelines/[id]/page.tsx, src/components/builder/{canvas,palette,pipeline-node,store}.tsx|ts, src/lib/connection-rules.ts (+ test), src/components/builder/store.test.ts.
- **Acceptance:** `make check`; vitest: undo covers a move and a config edit; rules reject source → generator per the fixture from the backend rules.
- **Depends on:** P32.

### P35: UI: builder config panels, save, run with progress, health, smart defaults
- **Features:** F-UI-34, F-UI-43, F-UI-44, F-UI-45, F-UI-46, F-UI-47, F-UI-48, F-UI-49, F-UI-50, F-UI-51, F-UI-54, F-UI-56.
- **Spec:**
  - 2947-2952, 2998-3056, 3069-3074, 3091-3096 (s3)
  - 5449-5455, 5505-5561, 5577-5584, 5594-5598 (s10)
  - 4266, 4271, 4279-4280
- **Build:**
  - Config panel shell + node output preview.
  - Per-type forms (pydantic-derived types from `schema.d.ts`):
    - source: project docs picker or upload; a failed upload shows the error, not a file name
    - chunker; embedder (model, dims, cost, availability)
    - vector store: pgvector, read-only info
    - retriever (strategy, top_k, alpha); reranker (method **+ model**, return k ≤ top_n)
    - generator (model, temperature, max tokens, system prompt)
  - Smart-default badges for **all** default keys from `GET /vocabulary` defaults.
  - Save: POST, or PATCH for an existing pipeline; errors are shown; "Saved" appears only on 2xx.
  - Health badge from `POST /pipelines/validate` (debounced) with per-node error rings.
  - Run: validate, then `POST /runs`, then SSE progress per node. Unreached nodes stay "not run". The result footer shows the answer summary.
- **Files:** src/components/builder/config/{panel,source-form,chunker-form,embedder-form,retriever-form,reranker-form,generator-form}.tsx, src/components/builder/{run-bar,health-badge}.tsx, a test file.
- **Acceptance:** `make check`; vitest: a failed save shows an error toast and no "Saved"; the run bar maps SSE node states.
- **Depends on:** P34.

### P36: UI: wizard, recommendation loader, tester panel, code export, cost estimate
- **Features:** F-UI-35, F-UI-52, F-UI-53, F-UI-55, F-UI-57.
- **Spec:**
  - 2953-2959, 3057-3068, 3075-3090, 3097-3103 (s3)
  - 5456-5462, 5562-5576, 5585-5605 (s10)
  - 4267, 4282-4283
- **Build:**
  - Wizard (doc type, doc count, question type, priority) → `POST /recommend` (the same contract the backend serves; covered by contract types) → summary → Apply builds the graph. If the canvas is not empty, a dialog asks to replace or merge.
  - Recommendation loader from the server-side draft.
  - Tester panel:
    - sample questions from `/sample-queries`, ask (Enter)
    - answer with citations, judge scores (or "judge failed"), trace timeline, chunks
    - run-again / different query
    - auto-validate (P21 job) with the grade
  - Export dialog: file tree + code viewer, copy, download zip, Python only (no fake language toggle).
  - Cost estimate footer chip + popover from `POST /cost/estimate-*` with a queries-per-month input.
- **Files:** src/components/builder/{wizard,tester-panel,export-dialog,cost-popover,recommendation-loader}.tsx, src/components/trace-timeline.tsx, a test file.
- **Acceptance:** `make check`; vitest: the wizard request body matches the `schema.d.ts` type (compile-time) and Apply creates 7 nodes from a fixture.
- **Depends on:** P35.

### P37: UI: benchmarks and datasets
- **Features:** X-BEN-03 (UI), X-BEN-04/05 (UI), dataset management.
- **Spec:** RESEARCH.md §4-5; spec 4191 (tracing display).
- **Build:**
  - `/benchmarks`: committed default results + project benchmark runs.
    - Sortable results table (config, MRR, hit@k, nDCG, latency, cost).
    - Charts (recharts): MRR vs cost-per-query scatter with the Pareto front; hit@k grouped bars for the top 5.
    - Calibration table (group, recommended config, rank, regret).
    - Contextual A/B table.
  - "Run benchmark on project" (dataset + sweep preset) with job progress.
  - `/datasets`: list, view items, import JSONL, synthesize from a project (job), edit or delete items. Labels distinguish curated from synthetic items.
- **Files:** src/app/benchmarks/page.tsx, src/app/datasets/page.tsx, src/components/bench/{results-table,pareto-chart,hitk-chart,calibration-table,run-dialog}.tsx, a test file.
- **Acceptance:** `make check`; vitest: the Pareto front computation and table sorting.
- **Depends on:** P28 (data from P18 and P22).

### P38: Full-stack Docker, demo seed, E2E
- **Features:** X-DEMO-01 (+ 9.0 release pipeline).
- **Spec:**
  - 3524-3529, 3838-3846
  - 4190 (reproducible release pipeline)
- **Build:**
  - `backend/Dockerfile`: multi-stage uv; `uv sync --frozen --no-dev`; non-root; `uvicorn --workers ${RETRIVEX_WEB_CONCURRENCY:-2}`; healthcheck on `/api/v1/health/ready`. The worker runs in a separate `worker` service (`retrivex worker`) and the api runs with `RETRIVEX_RUN_WORKER=false`.
  - `frontend/Dockerfile`: `output: "standalone"`, prod deps only, `node server.js`.
  - `compose.yaml`:
    - `db`: no host port
    - `migrate`: `retrivex migrate && retrivex seed-presets && [ "$RETRIVEX_SEED_DEMO" = true ] && retrivex seed-demo --if-empty`
    - `api`, `worker`, `web` (port 3000)
    - secrets from `.env`; `.env` is auto-created from `.env.example` by `make demo` if missing
  - `retrivex seed-demo`:
    - demo user `demo@retrivex.local` / `retrivex-demo`
    - project "Acme sample corpus" with `samples/corpus`, processed, chunked and embedded (hash)
    - the golden dataset imported
    - one evaluation run and one benchmark run (small sweep)
    - one pipeline from the `balanced-qa` preset
  - Playwright `frontend/e2e/smoke.spec.ts` (chromium): log in as demo → project shows ready docs → query returns results → open pipeline → run → answer shown → benchmarks page shows the table.
  - `scripts/smoke-stack.sh`: `docker compose up -d --build`, wait for ready (with timeout), `pnpm exec playwright test`, `docker compose down`.
  - `make demo`, `make e2e`.
- **Files:** backend/Dockerfile, backend/.dockerignore, frontend/Dockerfile, frontend/.dockerignore, compose.yaml, cli.py (seed-demo, migrate), frontend/playwright.config.ts, frontend/e2e/smoke.spec.ts, scripts/smoke-stack.sh, Makefile.
- **Acceptance:** `scripts/smoke-stack.sh` exits 0 (it writes `logs/smoke.log` and `logs/smoke.done`; run it in the background per the long-job rule). If Docker or browsers are unavailable, record a BLOCKED entry in the build log and still make `docker compose config` pass.
- **Depends on:** P27, P37.

### P39: Documentation and write-up
- **Features:** 9.0 docs-from-code; RESEARCH "found and fixed"; the final feature checklist.
- **Spec:**
  - 3818-3836 (8.0 top 15)
  - 4196
  - 5606-6200 (section 11 checklist: skim headers only; use `grep -n 'F-XXX'` to tick items)
- **Build:**
  - `retrivex routes --markdown > docs/api.md`, plus a test that it is in sync.
  - `docs/architecture.md`: Mermaid component diagram, data flow, job model, embedding storage, offline providers.
  - `docs/found-and-fixed.md`: one entry per 8.0 issue (1-15) with: the defect, the fix in the rebuild, **the test that proves it** (`path::test_name`), and the deferred items.
  - Finalise `docs/benchmark-report.md` (about 1,500 words) on "Which chunking × retrieval × reranking wins on this corpus, does the recommender pick it, and does contextual chunking pay off?", with the honest caveats.
  - `README.md`:
    - pitch; screenshots placeholder with instructions to record a 60-second GIF
    - quickstart (`make demo`); dev setup
    - results table copied from the bench results
    - feature map; tech stack; "offline by default, real providers via env"
  - `scripts/feature-coverage.sh` must list no MVP ID as uncovered. Add `# covers:` tags where they are missing.
- **Files:** docs/{api,architecture,found-and-fixed,benchmark-report}.md, README.md, cli.py (routes command), tests/unit/test_docs_sync.py, scripts/feature-coverage.sh (finalise).
- **Acceptance:** `make check`; `scripts/feature-coverage.sh --strict` exits 0 for the MVP list; `B: uv run pytest tests/unit/test_docs_sync.py`.
- **Depends on:** all.

### Later phases (post-MVP, plan only)

- **L1 advanced retrievers** (F-RET-07, 08, 10, 12, 13, 14, 15, 16).
  - Spec 1227-1260, 1278-1292, 1310-1378; s10 4678-4732.
  - Build them against `SearchBackend` with typed LLM failures, project-scoped (document-summary stage 1 too), using the **rewritten** query's embedding.
  - Add them to the sweep as an "llm" sweep.
- **L2 rerankers** (F-RRK-04 Cohere via httpx with respx tests; F-RRK-09 pairwise with a true merge sort and bounded concurrency; FlashRank model as an optional extra).
  - Spec 1439-1450, 1514-1528, 1462-1482.
- **L3 PDF geometry** (F-CHK-13, F-UI-18, F-UI-29).
  - Spec 950-961, 2834-2838, 2914-2920; s10 4537-4542, 5333-5337, 5413-5420.
  - pdfplumber char boxes cached per document version; pdf.js overlay in the visualizer.
- **L4** real-provider benchmark run (OpenAI embeddings + cross-encoder + GPT judge), committed as `bench/results/real/`.
- **L5** late chunking, ColPali mode, MCP server for exported pipelines, side-by-side pipeline comparison view.

---

## 4. Global conventions (every builder must follow)

### 4.1 Phase protocol
1. Read `AGENTS.md`, this section 4, section 5 and **only your phase** in section 3. Read only the listed spec ranges. Read code from earlier phases only as needed: use `grep`, and avoid whole-tree reads.
2. Start from a clean tree: `git status` must be clean and the last phase tag must exist (`git tag -l 'phase/*'`).
3. Implement. Write tests alongside the code. Tag every test with its feature IDs in a comment or docstring: `# covers: F-CHK-03, F-CHK-01`.
4. Run `make check`, `make test-int` (if the phase touches the DB) and the phase's acceptance commands. All must pass.
5. Append to `docs/build-log.md`:
   ```
   ## P07 — <title> — DONE|PARTIAL|BLOCKED
   - Features: ...
   - Acceptance: <commands run, pass/fail>
   - Deviations/decisions: ...
   - Follow-ups for later phases: ...
   ```
6. Commit (section 4.5), then `git tag phase/P07`.
7. If something is blocked after 2 honest attempts:
   - choose the simplest approach that complies with the spec, record it under Deviations, and continue
   - never delete or weaken an existing test to get green
   - `pytest.mark.xfail(reason=...)` / `it.skip` is allowed only with a build-log entry
   - if the environment lacks Docker, a network or a browser, mark the step BLOCKED with the exact error and continue with the rest of the phase
8. Stay in scope: do not start the next phase. Do not refactor earlier phases except where your phase requires it, and then update their tests.

### 4.2 Commands
- First time: `make setup`.
- Node: `source ~/.nvm/nvm.sh` before any `pnpm` or `node` call in a non-interactive shell (the Makefile does this).
- Backend unit: `cd backend && uv run pytest tests/unit -q`
- Backend integration: `make test-int` (starts dev Postgres on 127.0.0.1:54329; test DB `retrivex_test`)
- Lint and typecheck: `cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy src`
- Frontend: `cd frontend && pnpm lint && pnpm typecheck && pnpm test` (and `pnpm build` in UI phases)
- Everything: `make check`. Contract (from P28): `make contract`.
- Add dependencies only with `uv add <pkg>` / `uv add --dev <pkg>` / `pnpm add <pkg>`, and commit the lockfiles. Prefer the libraries already chosen in section 1.2. A new runtime dependency must be justified in the build log.
- Long jobs (Docker builds, e2e, full sweeps over 2 minutes): run in the background, writing `logs/<name>.log` and `logs/<name>.done` (add `logs/` to `.gitignore`). Check once; never use sleep-poll loops.

### 4.3 Code style
- **Python 3.12**:
  - full type hints; mypy clean; ruff clean; ruff format
  - Pydantic v2 for every request and response schema (`extra="forbid"` on requests)
  - SQLAlchemy 2.0 typed `Mapped[...]`
  - async endpoints; CPU-heavy work (PDF parsing, numpy over large arrays, local models) via `anyio.to_thread.run_sync`
- **Modules**: pure logic (chunking, retrieval strategies, metrics, cost, signals, recommend) has **no** FastAPI or DB imports. API routers are thin; orchestration lives in `services/`.
- **API**:
  - every route under `/api/v1`
  - the error envelope from P01 only
  - pagination `{items,total,page,per_page}`
  - non-owned resources return 404
  - model-calling routes use the `limit_model_calls` dependency
  - long work becomes a job (202 `{job_id}`)
- **Data**: UUID ids; timestamps timezone-aware UTC (`datetime.now(UTC)`). Schema changes go only through the phase's numbered Alembic migration; never `create_all`.
- **Errors**: no silent fallbacks. Any degraded path returns an explicit `status` / `source` / `error` field (spec 8.0 #6). No bare `except:`; catch narrowly and log with the request id.
- **Privacy**: never log document text, prompts or answers; log ids, sizes and timings only. No absolute personal paths in code or docs.
- **Config**: all settings in `config.py` with a `RETRIVEX_` prefix and the defaults listed in `.env.example`. One source of defaults (chunk 512/50 chars, top_k 5, alpha 0.7, MMR λ 0.5, fetch_k 20, RRF k 60), served to the UI via `/vocabulary`.
- **TypeScript**:
  - strict mode; no `any`; API calls only through the generated client
  - server state via TanStack Query; local UI state via zustand only in the builder
  - Tailwind; accessible labels on every control
  - keyboard-reachable actions
  - `data-testid` on controls the e2e test uses
  - status shown as text + colour, never colour alone

### 4.4 Environment variables (P00 lists all in `.env.example`)

| Variable | Default |
|---|---|
| `RETRIVEX_ENVIRONMENT` | `development` |
| `RETRIVEX_DEBUG` | `false` |
| `RETRIVEX_SECRET_KEY` | dev placeholder; required in production |
| `RETRIVEX_DATABASE_URL` | `postgresql+asyncpg://retrivex:retrivex@localhost:54329/retrivex` |
| `RETRIVEX_TEST_DATABASE_URL` | (set by `make test-int`) |
| `RETRIVEX_UPLOAD_DIR` | `./uploads` |
| `RETRIVEX_MAX_UPLOAD_SIZE_MB` | `100` |
| `RETRIVEX_ZIP_MAX_TOTAL_MB` | `500` |
| `RETRIVEX_ZIP_MAX_ENTRIES` | `1000` |
| `RETRIVEX_CORS_ORIGINS` | `http://localhost:3000` |
| `RETRIVEX_RATE_LIMIT_PER_MINUTE` | `100` |
| `RETRIVEX_ALLOW_REGISTRATION` | `true` |
| `RETRIVEX_RUN_WORKER` | `true` |
| `RETRIVEX_WORKER_CONCURRENCY` | `2` |
| `RETRIVEX_DEFAULT_EMBEDDING_MODEL` | `retrivex-hash-384` |
| `RETRIVEX_LLM_PROVIDER` | `auto` (or `fake`, `openai_compat`) |
| `RETRIVEX_LLM_BASE_URL` | unset |
| `RETRIVEX_LLM_API_KEY` | unset |
| `RETRIVEX_LLM_MODEL` | `gpt-4o-mini` |
| `OPENAI_API_KEY` | unset |
| `COHERE_API_KEY` | unset |
| `RETRIVEX_ENABLE_NLI` | `false` |
| `RETRIVEX_CONTEXTUAL_MAX_DOC_CHARS` | `24000` |
| `RETRIVEX_SEED_DEMO` | `true` (compose) |
| `RETRIVEX_API_URL` | `http://localhost:8000` (frontend server) |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | `retrivex` / `retrivex` / `retrivex` (dev only) |

### 4.5 Test strategy
- **Unit** (`tests/unit`): no network and no DB. HTTP is mocked with `respx`. Property tests use `hypothesis` (chunker invariants, retrieval contract). Worked numeric examples for every metric and cost formula.
- **Integration** (`tests/integration`, marker `integration`): real Postgres + pgvector via `make test-int`; alembic upgrade; truncation between tests; jobs run with `await worker.run_until_idle()`. They **must not be skipped** in a DONE phase.
- **Offline determinism**: tests use `retrivex-hash-384` and the `fake` LLM. No test may call a real provider. Tests that need sentence-transformers carry `@pytest.mark.local_models` and are skipped unless the extra is installed.
- **Frontend**: Vitest + Testing Library on production modules (no copies of logic); network mocked at the generated client; Playwright e2e only in P38.
- **Regression proof**: every spec 8.0 issue gets a named test (listed in `docs/found-and-fixed.md` in P39).

### 4.6 Commits and git
- Local only: **never add a remote, never push**, never force, never rewrite history from earlier phases.
- Conventional Commits: `<type>(<scope>): <subject ≤72 chars>`. Types: feat, fix, test, refactor, docs, build, chore. Scope = area (`chunking`, `api`, `ui`, `bench`, ...).
- Body:
  ```
  Phase: P07
  Features: F-CHK-01, F-CHK-03, F-CHK-04, F-CHK-05, F-CHK-06

  <what and why, 1-5 lines>

  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  ```
- One or more commits per phase; the tree is green at the phase tag `phase/PNN`. Never commit `.env`, uploads, `logs/`, caches or model weights.

---

## 5. Decisions made (and risks)

Copied into `docs/decisions.md` in P00. Each decision resolves a spec open question (Appendix B, lines 6729-6888) or a gap.

### 5.1 Product and architecture decisions

| # | Decision | Resolves |
|---|---|---|
| D1 | Sign-in from the start: email/password, JWT httpOnly cookie, per-owner scoping, 404 on foreign ids, admin role for preset seeding. Public: health, auth, guide GETs, `/cost/pricing`, `/bench/summary`. | PQ-01, 8.0 #1 |
| D2 | Postgres-backed job queue with an in-process or standalone worker; survives restart (stale-heartbeat requeue). No Redis. | PQ-02, 8.0 #7 |
| D3 | Progress via SSE, not WebSocket. | F-PRJ-13 |
| D4 | Server-side pipeline execution only; topological runner, per-node errors, independent branches continue, checkpoint and resume. The browser never orchestrates. | PQ-03 |
| D5 | One node vocabulary of 7 types: `source, chunker, embedder, vector_store, retriever, reranker, generator`. | PQ-04 |
| D6 | No evaluator node. Evaluation lives in the Benchmarks and Evaluations features. Comparison is via benchmark tables (pipeline side-by-side view → L5). | PQ-05 |
| D7 | Chunk size and overlap in **characters** everywhere; default 512/50; overlap < size enforced. | PQ-06, PQ-19, 8.0 #4 |
| D8 | Keep `fixed`; drop `agentic`. One registry of 9 chunkers. | PQ-07, 8.0 #5 |
| D9 | Strategy guide has 18 retrieval entries (17 registry keys + `keyword`); unavailable ones are flagged. | 6769, PQ-08 |
| D10 | Query method names = registry keys (`semantic`, `keyword`, `hybrid`, `mmr`, ...); augmentation names `multi_query`, `hyde`, `expansion`. | PQ-09 |
| D11 | Embedding catalogue lists only instantiable models plus offline `retrivex-hash-*`. Prices are in one dated table marked `verified:false`. | PQ-10, PQ-23 |
| D12 | ZIPs are extracted and analysed per entry; an all-failed analysis returns `failed`. | PQ-11, PQ-12 |
| D13 | Alembic is the only schema path; no SQLite anywhere. | PQ-13, PQ-18 |
| D14 | Prompts are written by us and kept verbatim in `docs/prompts.md` with a sync test. | PQ-21 |
| D15 | Code export is Python only; no language toggle. | PQ-24 |
| D16 | Per-model embedding storage: `chunk_embeddings(model_id, dim, vector)` with partial HNSW indexes per dim (384, 768, 1024, 1536). Dims over 2000 use exact scan. | 8.0 #3 |
| D17 | Offline-first providers. `retrivex-hash-384` is the default embedder and `fake` the default LLM when no keys are set. Every output carries `provider`, so fake results are always labelled. Real providers are enabled by env vars. | No API keys available |
| D18 | Retrieval logic is written once against `SearchBackend`, with two backends: Postgres (product) and memory (benchmark, exported app). Keyword scoring differs (ts_rank_cd vs BM25); this is documented and covered by contract tests. | 8.0 #2, #11 |
| D19 | Parent-document retrieval = small-to-big neighbour expansion (no separate parent rows). | F-RET-05 |
| D20 | Golden relevance is span-based (evidence quotes resolved to char spans; a chunk is relevant at ≥ 50% span overlap), so different chunkers compare fairly. Golden labels are **agent-curated**, not human; reports say so. | Benchmark validity |
| D21 | Contextual chunking keeps `text` as the exact source slice; the context goes in `metadata.context` / `embed_text`. Offline context is deterministic (title + heading path), the LLM context is optional, and reports say which. | F-CHK-11 |
| D22 | Legacy `.doc` is rejected with 415 and a clear message; there is no OCR (L-phase). | F-DOC-07 |
| D23 | Zero-shot NLI classifier is optional (`local` extra, off by default); keyword + signal classifier by default. | F-ANL-03 |
| D24 | FlashRank name maps to a BM25 reranker that reports `implementation:"bm25"`. BGE is a cross-encoder model option. Cross-encoders need the `local` extra and otherwise give a typed "unavailable" error. | F-RRK-05, F-RRK-06 |
| D25 | Rate limiting is in-process and per user (single API process for the limiter; multiple uvicorn workers multiply the limit, which is documented). | X-RL-01 |
| D26 | The frontend reaches the API through a Next.js route-handler proxy whose URL is read at runtime. | 8.0 project-wide |
| D27 | Timestamps are timezone-aware UTC (the spec said without timezone). | Correctness |
| D28 | Recommendations and pipeline hand-offs are stored server-side (draft pipelines), never in browser storage. | 8.0 #14 |

### 5.2 Risks

| # | Risk | Mitigation |
|---|---|---|
| R1 | **Scope and runtime.** 40 phases is a lot for one night. | Phases are ordered so that P00-P22 give a complete, demoable backend + CLI benchmark. Section 2.3 lists the minimum UI cut. Each phase is independently green and tagged. |
| R2 | **Docker unavailable to builders.** Integration tests and e2e then cannot run. | Phases still pass unit tests and record BLOCKED in the build log. The orchestrator should verify Docker before P01. |
| R3 | **Network** is needed for `uv sync` / `pnpm install` / Playwright browsers. | If it is missing, builders record BLOCKED. There is no runtime network need. |
| R4 | **Benchmark credibility.** The hash embedder and fake LLM make the absolute numbers weak. | Reports are explicit about providers and label sources. L4 adds a real-provider run. The relative comparison and the harness are the portfolio value. |
| R5 | **Next.js/React version drift** (create-next-app may install newer versions). | Builders use what it installs and record the versions; no pinning to unknown versions. |
| R6 | **Spec details not read in this plan.** Per-feature formulas live in s3. | Builders must read their ranges; where s3 conflicts with this plan, the decisions in section 5 win, and other s3 details win over the plan's summaries. |
| R7 | **Cross-phase interface drift** (for example `RetrievedChunk`, `LLMTask`, the vocabulary). | Changes must be additive. A builder changing a shared type updates all callers and tests in the same phase and notes it in the build log. |
| R8 | **Long builds hitting context limits.** | Phases are sized at ≤ 10 files. If a builder approaches its context limit, it commits a green partial state, logs PARTIAL with the remaining items, and the orchestrator dispatches a follow-up "PNNb". |
