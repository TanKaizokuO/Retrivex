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
