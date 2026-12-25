SHELL := /bin/bash
NVM := source $$HOME/.nvm/nvm.sh >/dev/null 2>&1;
COMPOSE_DEV := docker compose -f compose.yaml -f compose.dev.yaml
TEST_DB_URL := postgresql+asyncpg://retrivex:retrivex@127.0.0.1:54329/retrivex_test
DEMO := docker compose -p retrivex-demo --env-file .env.demo
CONTRACT := frontend/src/lib/api/openapi.json frontend/src/lib/api/schema.d.ts

.PHONY: setup lint typecheck test check contract contract-gen db-up db-down test-int dev-api dev-web demo demo-down e2e

setup:
	cd backend && uv sync
	cd frontend && $(NVM) pnpm install

lint:
	cd backend && uv run ruff check . && uv run ruff format --check .
	cd frontend && $(NVM) pnpm lint

typecheck:
	cd backend && uv run mypy src
	cd frontend && $(NVM) pnpm typecheck

test:
	cd backend && uv run pytest tests/unit -q
	cd frontend && $(NVM) pnpm test

check: lint typecheck test contract

# After any change to a route or schema: `make contract-gen`, then commit both files.
contract-gen:
	cd backend && uv run retrivex openapi --out ../frontend/src/lib/api/openapi.json
	cd frontend && $(NVM) pnpm gen:api

# Fails when the committed contract is not the one the code gives.
contract: contract-gen
	git diff --exit-code -- $(CONTRACT)

db-up:
	$(COMPOSE_DEV) up -d --wait db

db-down:
	$(COMPOSE_DEV) down

# Starts the dev db, creates the retrivex_test database if missing, runs integration tests.
test-int: db-up
	@$(COMPOSE_DEV) exec -T db sh -c 'psql -U "$$POSTGRES_USER" -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='"'"'retrivex_test'"'"'" | grep -q 1 || psql -U "$$POSTGRES_USER" -d postgres -c "CREATE DATABASE retrivex_test"'
	cd backend && RETRIVEX_TEST_DATABASE_URL=$(TEST_DB_URL) uv run pytest -m integration

dev-api:
	cd backend && uv run uvicorn retrivex.main:app --reload --no-proxy-headers --host 127.0.0.1 --port 8000

dev-web:
	cd frontend && $(NVM) pnpm dev

# The whole stack with the demo data, on http://127.0.0.1:3000 (README "Run the demo").
demo:
	scripts/demo-env.sh
	$(DEMO) up -d --build --wait

# Stops the demo and keeps its volumes.
demo-down:
	$(DEMO) down

# The browser test against a fresh stack of its own (port 3100), removed afterwards.
e2e:
	scripts/smoke-stack.sh
