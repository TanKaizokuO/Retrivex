# Retrivex: repo guide for coding agents

Retrivex is a RAG pipeline builder, recommender and benchmark harness. Canonical inputs, never edited:
`Retrivex-FEATURE_SPEC.md` (691 KB), `RESEARCH.md`, `BUILD_PLAN.md`. The work is split into phases P00-P39 in
`BUILD_PLAN.md` section 3. Decisions D1-D28 and risks live in `docs/decisions.md`.

## Hard rules
- **Never read `Retrivex-FEATURE_SPEC.md` whole.** Use `scripts/spec-slice.sh F-XXX-NN ...` or `sed -n A,Bp` on the
  line ranges your phase lists.
- Pushing to the existing `origin` is approved by the owner (2026-12-24), but only the orchestrator pushes; builders
  commit and tag locally. Never add or change a remote, never force-push, never rewrite pushed history. This replaces
  "never push" in `BUILD_PLAN.md` 4.6. Making the repository public is a separate owner decision.
- Never delete or weaken a test to get green. `xfail` / `skip` only with a `docs/build-log.md` entry.
- Never log document text, prompts or answers. No absolute personal paths in code or docs.
- Never commit `.env`, `uploads/`, `logs/`, caches or model weights.
- Stay in scope: do not start the next phase.

## Layout
`backend/` (Python 3.12, FastAPI, uv; package `src/retrivex`), `frontend/` (Next.js App Router, pnpm),
`scripts/`, `docs/`, `samples/`, `bench/`. `compose.yaml` is the stack (db port not published);
`compose.dev.yaml` publishes the db on `127.0.0.1:54329`. Full layout: `BUILD_PLAN.md` 1.3.

## Commands
- First time: `make setup`. Everything: `make check` (lint + typecheck + unit tests, backend and frontend).
- Backend unit: `cd backend && uv run pytest tests/unit -q`
- Backend lint/type: `cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy src`
- Integration (real Postgres + pgvector): `make test-int` (db on 127.0.0.1:54329, test DB `retrivex_test`).
- Frontend: `cd frontend && pnpm lint && pnpm typecheck && pnpm test` (`pnpm build` in UI phases).
  In a non-interactive shell run `source ~/.nvm/nvm.sh` first (the Makefile does).
- API contract: after changing a route or schema (or merging a branch that did), run `make contract-gen`
  and commit `frontend/src/lib/api/{openapi.json,schema.d.ts}`; never merge them by hand. `make contract`
  (part of `make check`) and `tests/unit/test_openapi_cli.py` fail when they are out of date.
- Generated documents: `cd backend && uv run retrivex docs` writes `docs/api.md` and the marked blocks of
  `README.md` and `docs/write-up.md`; run it after changing a route (`--check` and `tests/unit/test_docs_sync.py`
  fail when they are out of date).
- `make db-up` / `make db-down`, `make dev-api`, `make dev-web`.
- Dependencies only via `uv add` / `uv add --dev` / `pnpm add`; commit the lockfiles. A new runtime dependency
  needs a line in the build log.
- Long jobs (> 2 min: Docker builds, e2e, sweeps): run in the background writing `logs/<name>.log` and
  `logs/<name>.done`; check once, never sleep-poll.
- Spec helpers: `scripts/spec-slice.sh ID...`, `scripts/feature-coverage.sh --strict` (every ID of
  `docs/features.md` that is not deferred needs a tagged test).

## Conventions (BUILD_PLAN.md section 4.3)
- Python: full type hints, mypy + ruff clean, Pydantic v2 (`extra="forbid"` on requests), SQLAlchemy 2.0 typed
  `Mapped[...]`, async endpoints, CPU-heavy work via `anyio.to_thread.run_sync`.
- Pure logic (chunking, retrieval, metrics, cost, signals, recommend) has no FastAPI or DB imports; routers are
  thin; orchestration lives in `services/`.
- API: all routes under `/api/v1`; one error envelope; pagination `{items,total,page,per_page}`; foreign
  resources return 404; model-calling routes use `limit_model_calls`; long work becomes a job (202 `{job_id}`).
- Data: UUID ids, timezone-aware UTC timestamps, schema only via numbered Alembic migrations (never `create_all`).
- No silent fallbacks: degraded paths return explicit `status` / `source` / `error`. No bare `except:`.
- Config: all settings in `config.py` with a `RETRIVEX_` prefix; defaults mirror `.env.example`. One defaults
  source (chunk 512/50 chars, top_k 5, alpha 0.7, MMR lambda 0.5, fetch_k 20, 40 candidates per hybrid leg, RRF k 60).
- TypeScript: strict, no `any`, API calls only through the generated client, TanStack Query for server state,
  accessible labels, `data-testid` on e2e controls, status as text plus colour.

## Tests (section 4.5)
Unit: no network, no DB, HTTP mocked with `respx`. Integration: marker `integration`, real Postgres, must not be
skipped in a DONE phase. Offline determinism: `retrivex-hash-384` embedder and `fake` LLM only; tests needing
sentence-transformers carry `@pytest.mark.local_models`. Tag tests with feature IDs: `# covers: F-CHK-03`.

## Phase protocol (section 4.1)
1. Read this file, BUILD_PLAN.md sections 4 and 5, and only your phase in section 3 plus its listed spec ranges.
2. Start from a clean tree and check `git tag -l 'phase/*'`.
3. Implement with tests alongside. 4. Run `make check`, `make test-int` (if the DB is touched) and the phase's
acceptance commands. 5. Append to `docs/build-log.md`:
`## Pnn — <title> — DONE|PARTIAL|BLOCKED` with Features, Acceptance, Deviations/decisions, Follow-ups.
6. Commit, then `git tag phase/Pnn`. 7. Blocked after 2 honest attempts: take the simplest spec-compliant
approach, record it, continue; mark BLOCKED with the exact error if Docker, network or a browser is missing.
8. Do not refactor earlier phases except where your phase requires it (then update their tests).

## Commits (section 4.6)
Conventional Commits `<type>(<scope>): <subject <= 72 chars>`; types feat, fix, test, refactor, docs, build,
chore. Body has `Phase: Pnn`, `Features: ...`, 1-5 lines of what and why, and the co-author trailer.
The tree is green at every `phase/Pnn` tag.

## Notes
`frontend/AGENTS.md` is generated by Next.js; read the docs under `frontend/node_modules/next/dist/docs/`
before writing Next.js code, because this Next major differs from older releases.
