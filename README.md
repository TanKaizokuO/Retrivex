<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/banner-dark.svg">
    <img src="docs/media/banner-light.svg" alt="Retrivex: build, recommend and measure retrieval pipelines for your own documents" width="100%">
  </picture>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/licence-MIT-0b6b75" alt="Licence: MIT"></a>
  <img src="https://img.shields.io/badge/Python-3.12-0b6b75?logo=python&logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/FastAPI-0b6b75?logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/Next.js-16-0b6b75?logo=nextdotjs&logoColor=white" alt="Next.js 16">
  <img src="https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-0b6b75?logo=postgresql&logoColor=white" alt="PostgreSQL 16 with pgvector">
  <img src="https://img.shields.io/badge/API%20key-not%20needed-0b6b75" alt="No API key needed">
</p>

<p align="center">
  <a href="#run-the-demo">Run the demo</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#features">Features</a> ·
  <a href="#measured-results">Measured results</a> ·
  <a href="#development">Development</a> ·
  <a href="#documents">Documents</a>
</p>

Retrivex is a workbench for question answering over your own documents (RAG). Upload files, and it
cuts them into chunks, searches them and answers with citations. It suggests a configuration with
its reasons, and benchmarks configurations against questions whose relevant passages are known. It
runs offline by default.

<p align="center">
  <img src="docs/media/demo.gif" alt="Recording of the demo: files, chunks, a question, a pipeline run and the benchmark results" width="100%">
</p>

**Does the suggestion help?** It was measured once on documents it had not seen:

<!-- generated:verdict -->
**The recommender is not shown to beat the fixed default (recursive 512/50, hybrid, no reranker). Use the default.** Held-out test, `BAAI/bge-small-en-v1.5` embeddings, 4 groups of documents: mean MRR@10 (higher is better) was 0.773 for the recommender and 0.792 for the default, a difference of -0.019. The recommender was higher in 0 groups, equal in 3 and lower in 1. In 3 of the 4 groups the recommendation is the default itself, so there the test cannot separate the two. Averaged over 4 groups, it was higher than a randomly chosen configuration (0.773 against 0.688; higher in 3 groups, equal in 0, lower in 1). With only 4 groups, no interval here is reliable.
<!-- /generated -->

What was measured and how far it reaches: [docs/write-up.md](docs/write-up.md).

## Run the demo

You need Docker with Compose. Everything runs on your machine with offline stand-in models: no API
key, nothing billed, and the generated answers are placeholders.

```sh
make demo        # builds, starts and seeds
make demo-down   # stops it and keeps the data
```

Then open http://127.0.0.1:3000 and sign in:

| E-mail | Password |
|---|---|
| `demo@retrivex.local` | `retrivex-demo` |

> [!WARNING]
> The demo password is published here, so the stack listens on the loopback interface only. Read the
> notes at the top of `.env.demo.example` and in `deploy/Caddyfile` before exposing it.

<details>
<summary><b>Settings, removal, missing demo data and the browser test</b></summary>

- **Settings:** the first `make demo` writes `.env.demo` with a random secret key and database
  password. Change settings there.
- **Remove the demo and its data:**
  `docker compose -p retrivex-demo --env-file .env.demo down -v`
- **The demo data is missing:** the seed failed and the stack started without it.
  `docker compose -p retrivex-demo --env-file .env.demo logs migrate` says why, and `make demo`
  tries again.
- **Browser smoke test:** `make e2e` runs it against a fresh stack of its own on port 3100 and
  removes that stack afterwards. It needs `pnpm install` in `frontend/` and
  `pnpm exec playwright install chromium`.

</details>

## Screenshots

<table>
  <tr>
    <td width="33%"><a href="docs/media/answer.png"><img src="docs/media/answer.png" alt="A question and its best passages"></a></td>
    <td width="33%"><a href="docs/media/chunks.png"><img src="docs/media/chunks.png" alt="The chunk visualizer"></a></td>
    <td width="33%"><a href="docs/media/benchmarks.png"><img src="docs/media/benchmarks.png" alt="The held-out test on the benchmarks page"></a></td>
  </tr>
  <tr>
    <td><b>Search.</b> The best passages for a question, with their scores.</td>
    <td><b>Chunks.</b> Where a method cuts a document, and where chunks overlap.</td>
    <td><b>Benchmarks.</b> The committed results, shown in the app.</td>
  </tr>
</table>

The screenshots and the recording show the demo stack on 2026-12-25. The question was picked because
the sample documents answer it; the answer text comes from the offline stand-in model.

## How it works

<p>
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/flow-dark.svg">
  <img src="docs/media/flow-light.svg" alt="Documents are chunked, embedded, searched, optionally reranked and answered with citations. An analysis of the documents suggests the settings, and a benchmark measures them with questions whose passages are known." width="100%">
</picture>
</p>

| Part | Built with |
|---|---|
| API and worker | Python 3.12, FastAPI, SQLAlchemy 2, Alembic, Pydantic 2 |
| Database and job queue | PostgreSQL 16 with pgvector |
| Web | Next.js 16, React 19, TypeScript, Tailwind CSS 4, TanStack Query, React Flow |
| Demo stack | Docker Compose with Caddy in front |

[docs/architecture.md](docs/architecture.md) has the parts, the data flow and the jobs.

## Features

| Area | What is there |
|---|---|
| **Projects and documents** | Sign-in, projects, upload of PDF, DOCX, text, code, ZIP and folders; extraction in a separate process |
| **Chunking** | 9 chunkers, preview and a chunk visualiser for text |
| **Embeddings** | Offline hash embedder; local and hosted models; vectors of several sizes side by side |
| **Retrieval and reranking** | Semantic, keyword, hybrid, MMR and other methods; rerankers; query rewriting |
| **Answers** | Questions over a project, with citations and a trace of time, tokens and cost per stage |
| **Analysis and advice** | Document analysis, a rule-based recommendation with reasons, a strategy guide, presets |
| **Pipelines** | A visual builder; runs on the server with progress, cancel and versioned saves |
| **Measurement** | Question sets, benchmarks, evaluations, cost estimates |
| **Export** | A Python project with the same chunking and retrieval code |

[docs/features.md](docs/features.md) lists 214 feature IDs: 197 built, 4 partly built and 13 not
built. "Built" means that the code is there and a test is tagged with the ID.

<details>
<summary><b>What is not built, or only partly</b></summary>

**Not built (deferred):**

- Retrieval methods: contextual compression, self-query, time-weighted, sub-query decomposition,
  step-back, adaptive, corrective and document-summary retrieval.
- Rerankers: Cohere and the pairwise language-model reranker.
- PDF views: chunk highlight boxes on the page, the overlay with hit-testing, and the project's
  shortcut to it.

**Partly built:** there is no Voyage embedding provider; the name `flashrank` runs a BM25 reranker;
pgvector is the only vector store; pages have no fade-in between them.

</details>

## Measured results

Written by `retrivex docs` from the committed files in `bench/results/`. The full tables are in
[docs/benchmark-report.md](docs/benchmark-report.md) and [docs/heldout-report.md](docs/heldout-report.md).

### In-sample calibration

<!-- generated:results -->
In-sample calibration: the rules were chosen on these same documents, so this table is not a test of the recommender. Mean regret in MRR@10 (the gap to the best configuration of each group; lower is better), 48 configurations per group.

| embedder | rules revision | groups | recommender | fixed default | random |
|---|---|---|---|---|---|
| `BAAI/bge-small-en-v1.5` | 3 | 4 | 0.029 | 0.044 | 0.104 |
| `retrivex-hash-384` | 3 | 4 | 0.109 | 0.167 | 0.134 |

Caveats: the questions and their labels were written by AI agents, not by people; 9 documents and 75 answerable questions; the language model is a stub, so the configurations it would rerank are left out of this table; the only real embedding model is one small local one, and `retrivex-hash-384` hashes tokens and is not a semantic model; search ran in memory, not in the product's Postgres (largest measured difference 0.014 MRR@10).
<!-- /generated -->

### Held-out test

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

## Models: offline by default

| | Default | What it does |
|---|---|---|
| Embedder | `retrivex-hash-384` | Hashes words into a vector; knows nothing about meaning |
| Language model | `fake` | Follows rules and writes placeholder answers |

Every result names the provider that made it. Real providers are turned on through environment
variables, for example `OPENAI_API_KEY`, `COHERE_API_KEY`, `RETRIVEX_LLM_BASE_URL` and
`RETRIVEX_DEFAULT_EMBEDDING_MODEL`. The hosted providers were tested with mocked HTTP only and never
run against the real services.

> [!WARNING]
> Hosted providers can cost money. An `OPENAI_API_KEY` that is already set in your shell counts:
> outside the demo it turns the hosted language model on, unless `RETRIVEX_LLM_PROVIDER=fake`.

Local sentence-transformer models and cross-encoders need the `local` extra
(`cd backend && uv sync --extra local`), which downloads model weights when they are first used.

## Development

You need Python 3.12 with [uv](https://docs.astral.sh/uv/), Node.js 22 with pnpm 10, and Docker with
Compose for the database.

```sh
make setup     # uv sync + pnpm install
make db-up     # Postgres + pgvector on 127.0.0.1:54329
(cd backend && uv run retrivex migrate)    # create the tables
make dev-api   # the API on http://127.0.0.1:8000, with the job worker
make dev-web   # in a second terminal: http://localhost:3000
```

Then make an account at http://localhost:3000/register. The demo also uses port 3000, so stop it
first. No `.env` file is needed: the settings and their defaults are listed in
[.env.example](.env.example), and the API reads them from the environment or from `backend/.env`.

| Command | What it runs |
|---|---|
| `make check` | Lint, types, unit tests and the API contract; needs no database |
| `make test-int` | Integration tests against the database server of `make db-up` |
| `make e2e` | The browser smoke test on a stack of its own |

[AGENTS.md](AGENTS.md) has the other commands.

## Limits

- It was built to run on one machine. See "Known limits" in
  [docs/architecture.md](docs/architecture.md#known-limits).
- The measurements come from a small corpus, questions written by AI agents and one small local
  embedding model. Measure on your own documents before you rely on a configuration.
- Nothing is hosted.

## Documents

| Document | What it holds |
|---|---|
| [Write-up](docs/write-up.md) | What was measured and what it can show |
| [Architecture](docs/architecture.md) | Parts, data flow, jobs and known limits |
| [API](docs/api.md) | Every route, written from the code |
| [Found and fixed](docs/found-and-fixed.md) | The fifteen problems of the earlier product and the mistakes of this rebuild, with the tests that hold the fixes |
| [Benchmark report](docs/benchmark-report.md), [held-out report](docs/heldout-report.md) | Generated reports |
| [Decisions](docs/decisions.md), [build log](docs/build-log.md), [build plan](BUILD_PLAN.md) | How it was built, mostly by AI coding agents. The plan refers to a feature specification and research notes that are not part of this repository |
| [Commit IDs](docs/commit-ids.md) | The commits named in the reports and the build log |

## Licence

MIT, see [LICENSE](LICENSE).

More of my projects: [github.com/TanKaizokuO](https://github.com/TanKaizokuO)
