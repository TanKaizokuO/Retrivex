# Retrivex

RAG pipeline builder, recommender and benchmark harness. This README is a stub; it is filled in during later
phases. Start with `AGENTS.md` for commands and conventions, `BUILD_PLAN.md` for the phase plan and
`docs/decisions.md` for design decisions.

Quick start (dev):

```
make setup     # uv sync + pnpm install
make check     # lint + typecheck + unit tests
make db-up     # Postgres + pgvector on 127.0.0.1:54329
```

## Run the demo

Needs Docker with Compose. Everything runs on this machine with offline stand-in models: no API key,
nothing billed, and the generated answers are placeholders.

```
make demo        # builds, starts and seeds; then open http://127.0.0.1:3000
make demo-down   # stops it and keeps the data
```

Sign in as `demo@retrivex.local` with the password `retrivex-demo`. The first `make demo` writes
`.env.demo` with a random secret key and database password; settings are changed there. The stack
listens on the loopback interface only, because that password is published: read the notes at the
top of `.env.demo.example` and in `deploy/Caddyfile` before exposing it. To remove the demo and its
data: `docker compose -p retrivex-demo --env-file .env.demo down -v`.
If the demo data is missing, the seed failed and the stack started without it:
`docker compose -p retrivex-demo --env-file .env.demo logs migrate` says why, and `make demo` tries
again.

`make e2e` runs the browser smoke test against a fresh stack of its own on port 3100 and removes it
afterwards (needs `pnpm install` in `frontend/` and `pnpm exec playwright install chromium`).
