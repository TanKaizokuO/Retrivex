# Decisions and risks

Copied from BUILD_PLAN.md section 5 in P00. Each decision resolves a spec open question (Appendix B, lines 6729-6888) or a gap. Later phases append dated amendments below the copied text; they do not rewrite it.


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
| D7 | Chunk size and overlap in **characters** everywhere; default 512/50; overlap at most half the size enforced (window overlap: half the window). | PQ-06, PQ-19, 8.0 #4 |
| D8 | Keep `fixed`; drop `agentic`. One registry of 9 chunkers. | PQ-07, 8.0 #5 |
| D9 | Strategy guide has 18 retrieval entries (17 registry keys + `keyword`); unavailable ones are flagged. | 6769, PQ-08 |
| D10 | Query method names = registry keys (`semantic`, `keyword`, `hybrid`, `mmr`, ...); augmentation names `multi_query`, `hyde`, `expansion`. | PQ-09 |
| D11 | Embedding catalogue lists only instantiable models plus offline `retrivex-hash-*`. Prices are in one dated table marked `verified:false`. | PQ-10, PQ-23 |
| D12 | ZIPs are extracted and analysed per entry; an all-failed analysis returns `failed`. | PQ-11, PQ-12 |
| D13 | Alembic is the only schema path; no SQLite anywhere. | PQ-13, PQ-18 |
| D14 | Prompts are written by us and kept verbatim in `docs/prompts.md` with a sync test. | PQ-21 |
| D15 | Code export is Python only; no language toggle. | PQ-24 |
| D16 | Per-model embedding storage: `chunk_embeddings(model_id, dim, vector)` with partial HNSW indexes per dim (384, 768, 1024, 1536). Dims over 2000 use exact scan. So do up to 10,000 candidate chunks (R6c): HNSW is approximate. | 8.0 #3 |
| D17 | Offline-first providers. `retrivex-hash-384` is the default embedder and `fake` the default LLM when no keys are set. Every output carries `provider`, so fake results are always labelled. Real providers are enabled by env vars. | No API keys available |
| D18 | Retrieval logic is written once against `SearchBackend`, with two backends: Postgres (product) and memory (benchmark, exported app). Both keyword searches match a chunk holding **any** query term, read the query as plain text (no quote or `-` operators) and rank differently: `ts_rank_cd` (occurrence counts, no IDF) against BM25; their stemmers and stop-word lists differ too. The contract tests check behaviour, not equal scores; `retrivex bench parity` measures the difference on the golden questions, an integration test bounds it at 0.1 MRR@10 and recall@10, and the benchmark report prints it. Until R1 (2026-12-23) the Postgres search required every term, so the published benchmark did not describe the product. | 8.0 #2, #11 |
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
| D29 | Pushing to the existing `origin` is approved by the owner (2026-12-24). Only the orchestrator pushes; no force-push, no rewriting of pushed history, no new remotes. Replaces "never push" in `BUILD_PLAN.md` 4.6. Making the repository public stays a separate owner decision. | Owner decision |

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

### 5.3 Amendments

**D18, 2026-12-24 (M1): one candidate-pool rule.** Each leg of `semantic`, `keyword`, `hybrid` and `metadata_filter`
fetches `max(40, fetch_k, 2 * top_k)` candidates (`retrieval/base.candidate_pool`), in the product and the benchmark.
This deviates from the spec's `2 * top_k` (F-RET-01..03) and `3 * top_k` (F-RET-09). The hybrid score is a min-max
over the pool, so the pool must not depend on how many results the caller asks for: before, the product (`top_k` 5),
the sweep (10) and the candidates for a reranker (20) each scored differently. A sweep gives every cell the same
breadth, `max(spec.fetch_k, 40, 2 * max(depth, candidates))`, reranked or not. 40 is what the old rule already gave a
reranked cell at 20 candidates, and pgvector's default `hnsw.ef_search`. The rule was not chosen by score: with the
hash embedder it makes the published fixed-default figure worse.

**D30, 2026-12-24 (R4): the recommender starts from the default.** The fixed default is recursive 512/50, hybrid, no
reranker. With content signals the recommender leaves it only where the in-sample evidence supported that
(`docs/build-log.md`, R4):

1. **Chunking:** recursive 512/50, or `code_aware` 400/0 above 30% code. The other rules and the size modifiers no
   longer decide; what they would have picked is listed as skipped (a change of size alone is stated
   in the reasons of the pick). This deviates from F-ANL-04 / F-REC-01 / F-SUG-04,
   whose decision function and modifiers still run in analysis and in the by-type suggestions.
2. **Retrieval:** always hybrid.
3. **Reranking:** none after a neural embedding model (any but `retrivex-hash-*`), on both paths; after the hash,
   the rules as before. `none` is a choice of the vocabulary, not a method of the rerank registry: a client leaves the
   `rerank` block out.

Chunks of 1024/100 had the lowest mean regret of the 48 grid cells and are **not** adopted: the best of 48 cells on 4
groups flatters itself, and with 6 to 10 chunks per index the top 10 returns nearly everything. Revisit on a larger
corpus.

The rules were chosen on the numbers that now flatter them. In-sample they equal the default in 3 of 4 groups with a
neural embedder, so they are not shown to beat it.
