# Retrivex

RAG pipeline builder, recommender and benchmark harness. This README is a stub; it is filled in during later
phases. Start with `AGENTS.md` for commands and conventions, `BUILD_PLAN.md` for the phase plan and
`docs/decisions.md` for design decisions.

<!-- generated:verdict -->
**The recommender is not shown to beat the fixed default (recursive 512/50, hybrid, no reranker). Use the default.** Held-out test, `BAAI/bge-small-en-v1.5` embeddings, 4 groups of documents: mean MRR@10 (higher is better) was 0.773 for the recommender and 0.792 for the default, a difference of -0.019. The recommender was higher in 0 groups, equal in 3 and lower in 1. In 3 of the 4 groups the recommendation is the default itself, so there the test cannot separate the two. Averaged over 4 groups, it was higher than a randomly chosen configuration (0.773 against 0.688; higher in 3 groups, equal in 0, lower in 1). With only 4 groups, no interval here is reliable.
<!-- /generated -->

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

`make e2e` runs the browser smoke test against a fresh stack of its own on port 3100 and removes it
afterwards (needs `pnpm install` in `frontend/` and `pnpm exec playwright install chromium`).

## Measured results

Written by `retrivex docs` from the committed files in `bench/results/`. The full tables are in
[docs/benchmark-report.md](docs/benchmark-report.md) and [docs/heldout-report.md](docs/heldout-report.md).

<!-- generated:results -->
In-sample calibration: the rules were chosen on these same documents, so this table is not a test of the recommender. Mean regret in MRR@10 (the gap to the best configuration of each group; lower is better), 48 configurations per group.

| embedder | rules revision | groups | recommender | fixed default | random |
|---|---|---|---|---|---|
| `BAAI/bge-small-en-v1.5` | 3 | 4 | 0.029 | 0.044 | 0.104 |
| `retrivex-hash-384` | 3 | 4 | 0.109 | 0.167 | 0.134 |

Caveats: the questions and their labels were written by AI agents, not by people; 9 documents and 75 answerable questions; the language model is a stub, so the configurations it would rerank are left out of this table; the only real embedding model is one small local one, and `retrivex-hash-384` hashes tokens and is not a semantic model; search ran in memory, not in the product's Postgres (largest measured difference 0.014 MRR@10).
<!-- /generated -->

<!-- generated:heldout -->
Held-out test, run once, `BAAI/bge-small-en-v1.5` embeddings, 4 groups of documents. Higher MRR@10 and lower regret are better.

| choice | groups | mean MRR@10 | mean regret |
|---|---|---|---|
| Recommender (rules revision 3) | 4 | 0.773 | 0.048 |
| Fixed default: recursive 512/50, hybrid, no reranker | 4 | 0.792 | 0.029 |
| Randomly chosen configuration (expected value) | 4 | 0.688 | 0.132 |
| Previous rules (revision 2) | 4 | 0.629 | 0.192 |

20 documents, 120 questions. Documents and questions were written by an AI agent, not by users, and the author had seen the repository's default settings (512/50, hybrid) in CLAUDE.md/AGENTS.md, which could favour the default and therefore R4; 4 groups from one author; short documents; one small embedder; search ran in memory, not in the product's Postgres (largest measured difference 0.014 MRR@10); no language model or cross-encoder; augmentations not measured; only the 48-cell grid defines "best" and "random".
<!-- /generated -->
