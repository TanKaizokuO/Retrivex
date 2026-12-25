# Architecture

Retrivex is a web app and a command line tool for retrieval pipelines: it takes documents, cuts
them into chunks, embeds the chunks, searches them, answers questions from what it found, and
measures which configuration retrieves best. This page says how the parts fit together and where
they stop working well. The routes are listed in [api.md](api.md), the decisions (D1, D2, ...) in
[decisions.md](decisions.md).

## Parts

The stack of `make demo` (`compose.yaml`):

```mermaid
flowchart LR
    browser[Browser] -->|HTTP, only published port| proxy[Caddy]
    proxy --> web[web: Next.js]
    web -->|"/api/v1/*"| api["api: FastAPI"]
    api --> db[(PostgreSQL 16 + pgvector)]
    worker[worker: retrivex worker] --> db
    api --- files[[uploads volume]]
    worker --- files
    api -.starts.-> children[child processes: extraction, analysis, chunking]
    worker -.starts.-> children
    api -.only when configured.-> providers[hosted LLM or embedding API]
    worker -.only when configured.-> providers
```

- **Caddy** is the only service with a published port (`127.0.0.1:3000` by default). It drops
  any `X-Forwarded-*` header an untrusted client sends and passes on one client address, refuses
  bodies over 502 MiB and sets no response timeout, so that job event streams stay open.
- **web** is the Next.js app. A route handler passes every `/api/v1/*` request on to the API; the
  API address is read when the server runs, not when it is built (D26). The browser never calls
  the API directly.
- **api** is FastAPI under uvicorn, one process by default (`RETRIVEX_WEB_CONCURRENCY`).
- **worker** runs background jobs. In the stack it is its own container and the API runs none
  (`RETRIVEX_RUN_WORKER=false`). In development (`make dev-api`) the API process runs the worker
  itself.
- **migrate** is a one-shot step before the other two: database migrations, the built-in presets
  and the demo data.
- **db** is PostgreSQL with pgvector. It holds everything except the uploaded files.

The web server and the proxy are on networks that do not reach the database. The API, the worker
and the database share one network; the database container can still make outbound connections.

The core of chunking, retrieval, metrics, cost and recommendation does not import FastAPI or the
database. Retrieval is written once against a `SearchBackend` interface with two implementations,
PostgreSQL and memory (D18). The app uses the first. The benchmark uses the second, and so does the
Python project that the app can export.

## Data flow

1. **Upload.** The API checks the request size and the session before it reads the body, stores
   each file, creates its row and queues one `document.process` job for each file.
2. **Extraction.** The worker reads each file in a new child process with a time, memory and
   output limit, and stores the text. A file that fails gets a failed state with a reason.
3. **Chunking and embedding.** A `project.chunk` job cuts the text into chunks and stores one
   vector per chunk and embedding model.
4. **Query.** A query runs inside the API request: search (semantic, keyword, hybrid and others),
   optional reranking, and an answer from the language model with citations. The response carries
   a trace with the time, provider, tokens and cost of each stage.
5. **Measurement.** Benchmarks and evaluations are jobs. They score retrieval against questions
   whose relevant passages are known as character spans (D20).

Analysis of files that are not saved (`/analyze`) runs inside the API request, with extraction in
the same kind of child process.

## Jobs

The job queue is a table in the same database (`jobs`, D2). There is no separate message broker.

- A worker claims a runnable job with `SELECT ... FOR UPDATE SKIP LOCKED` and gets a lease token
  that is new for every claim. Users with nothing running go first, then the oldest job.
- While the job runs, the worker renews the lease every 15 seconds. All writes to the job name the
  lease, so a worker that lost a job cannot overwrite its state.
- A job whose lease is older than 60 seconds goes back to the queue. When its attempts are used
  up it is marked failed.
- A worker that is stopped (`SIGTERM`) puts its running jobs back in the queue at once and does not
  count the attempt. They start again from the beginning; a pipeline run keeps its finished nodes.
- A job may be tried up to 3 times with growing pauses. Jobs that would spend model calls again,
  such as analyses, evaluations, benchmarks and pipeline runs, get one attempt.
- The browser follows a job with server-sent events (`GET /api/v1/jobs/{id}/events`, D3). The API
  reads the job row twice a second and sends a keep-alive comment every 15 seconds.

## Child processes

Parsing a file, and analysing or chunking a large text, can take very long or use much memory.
Both run in a new Python process (`isolation.py`) that gets no settings and no secrets, and is
killed when it passes its limit or the request is cancelled.

| Work | Runs in a child | Default limits | In the demo stack |
|---|---|---|---|
| Extraction | always | 120 s, 1024 MB, 4 at a time | 512 MB, 2 at a time |
| Analysis | texts over 200,000 characters | 300 s, 2048 MB, 2 at a time | 1024 MB, 1 at a time |
| Chunking without a model | texts over 200,000 characters | 120 s, 2048 MB, in the same 2 places | 1024 MB |

The numbers "at a time" are per server process. One user can hold one extraction child and one
analysis or chunking child at a time; a request that waits more than 30 seconds for one gets 429.

## Embedding storage

Vectors are in one table, `chunk_embeddings(chunk_id, model_id, dim, vector)` (D16), so a chunk
can have vectors of several models, of different sizes.

- There is one partial HNSW index for each of the sizes 384, 768, 1024 and 1536.
- pgvector cannot build an HNSW index above 2,000 dimensions, so those are searched exactly.
- Up to 10,000 candidate chunks the search is also exact. Above that HNSW is approximate: it can
  miss a chunk that belongs in the result.

Keyword search uses PostgreSQL full-text search. A chunk matches when it holds any of the query
words (D18).

## Models and providers

The app works without any API key and without network access (D17):

- `retrivex-hash-384` is the default embedder. It hashes words into a vector. It is deterministic
  and knows nothing about meaning.
- The `fake` provider is the default language model. It is a rule-based stub.

Every result names the provider that made it, so stub output is labelled as such. A hosted
embedder or an OpenAI-compatible language model is used only when its key or address is set in the
environment. Local sentence-transformer embedders and cross-encoder rerankers need the `local`
Python extra. The committed benchmark results were made with local and offline models.

## Access and limits

- Sign-in is email and password (Argon2id), with a JWT session cookie that lasts seven days. Each
  row belongs to one user; another user's ID answers 404 (D1).
- Public routes are health, sign-in, the strategy guide, the price list and the committed benchmark results
  ([api.md](api.md) marks them).
- Model-calling routes allow 100 calls per user and minute. Paid calls also count against a daily
  cap (2,000 per user). Offline providers cost nothing.
- Each user may keep 2,048 MB, 5,000 documents and 100 datasets, and may run two uploads at once.
- Request bodies are capped, and a body that pauses for 30 seconds is refused.

All defaults are in `backend/src/retrivex/config.py`; each can be set with a `RETRIVEX_` variable.

## Known limits

These are known and not fixed. The [build log](build-log.md) has the measurements.

**One machine, one process.**

- The per-minute rate limit, the upload slots and the child slots are kept in memory in each
  process. With several API processes each limit is multiplied (D25). More than one API or worker
  process has not been tested.
- Uploaded files are on a local volume, so all services must run on one host.

**Jobs and concurrency.**

- A worker that is killed, not stopped, leaves its jobs until their leases expire, and a job with
  one attempt then fails.
- A job that starts again after a stop pays again for the model calls it repeats.
- A job that waits for its owner's child process keeps a worker slot, and one user can fill every
  worker slot while nobody else is waiting. Long jobs are not interrupted for others.
- A benchmark started in the app is refused when the project's text times its chunkers and
  embedding models counts as more than 10 MB (`RETRIVEX_BENCHMARK_MAX_TEXT_MB`), because the worker
  holds every chunk and vector in memory. The count is an estimate. Evaluations, self-tests and
  question synthesis are refused above 100 MB of text.
- Creating or importing a dataset loads all text of its project in the API process, with no limit
  but the user's storage limit.
- Semantic and contextual chunking call models, so they run in a thread, not in a child. The first
  split before the first model call has no time limit. With the optional NLI classifier the
  analysis child has no memory limit.

**Deployment.**

- The demo stack serves plain HTTP on the loopback interface, so browsers use HTTP/1.1 and follow
  at most six jobs at a time. `deploy/Caddyfile` says how to serve a host name with TLS. That was
  not tested, and nothing is hosted.
- The stack was not tested on arm64, macOS or Windows.

**Not measured.**

- No hosted model was ever called: hosted providers were tested with mocked HTTP only.
