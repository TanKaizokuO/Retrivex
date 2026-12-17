SHELL := /bin/bash
NVM := source $$HOME/.nvm/nvm.sh >/dev/null 2>&1;
COMPOSE_DEV := docker compose -f compose.yaml -f compose.dev.yaml
TEST_DB_URL := postgresql+asyncpg://retrivex:retrivex@127.0.0.1:54329/retrivex_test

.PHONY: setup lint typecheck test check db-up db-down test-int dev-api dev-web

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

check: lint typecheck test

db-up:
	$(COMPOSE_DEV) up -d --wait db

db-down:
	$(COMPOSE_DEV) down

# Starts the dev db, creates the retrivex_test database if missing, runs integration tests.
# pytest exit code 5 (no tests collected) is tolerated until the first integration test lands (P01).
test-int: db-up
	@$(COMPOSE_DEV) exec -T db sh -c 'psql -U "$$POSTGRES_USER" -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='"'"'retrivex_test'"'"'" | grep -q 1 || psql -U "$$POSTGRES_USER" -d postgres -c "CREATE DATABASE retrivex_test"'
	cd backend && RETRIVEX_TEST_DATABASE_URL=$(TEST_DB_URL) uv run pytest -m integration; rc=$$?; \
		if [ $$rc -eq 5 ]; then echo "no integration tests collected yet (ok before P01)"; exit 0; fi; exit $$rc

dev-api:
	cd backend && uv run uvicorn retrivex.main:app --reload --host 127.0.0.1 --port 8000

dev-web:
	cd frontend && $(NVM) pnpm dev
