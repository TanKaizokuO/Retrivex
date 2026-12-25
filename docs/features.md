# Features

Every feature ID of this project and its state. The `F-` IDs come from the specification of
the earlier product that Retrivex rebuilds. The `X-` IDs were added by the rebuild.

- **built**: the code is here and at least one test is tagged with the ID
  (`covers: <ID>`). It does not mean that every detail of the specification was checked again.
- **partly**: part of the feature is missing. The notes below say which part.
- **not built (deferred)**: left out on purpose, for a later phase (L1 LLM-based retrievers,
  L2 hosted and slow rerankers, L3 PDF geometry). The retriever and reranker lists of the API
  show the deferred ones as not available, with the reason.

`scripts/feature-coverage.sh --strict` fails when an ID that is not deferred has no tagged test.

214 IDs: 197 built, 4 partly, 13 not built (deferred).

Phases are the ones of `BUILD_PLAN.md`; what each phase did is in
[build-log.md](build-log.md).

| ID | Name | Status | Phase |
|---|---|---|---|
| F-PRJ-01 | Project CRUD (create, list, detail, update, delete) | built | P02 |
| F-PRJ-02 | Project document membership and removal | built | P05 |
| F-PRJ-03 | Project sample query suggestions | built | P16 |
| F-PRJ-04 | Project retrieval self-test (validate) | built | P21 |
| F-PRJ-05 | Project LLM chunk judge | built | P13 |
| F-PRJ-06 | Pipeline definition CRUD | built | P24 |
| F-PRJ-07 | Pipeline single-step execution (JSON and streaming) | built | P25 |
| F-PRJ-08 | Pipeline execution queue and history | built | P25 |
| F-PRJ-09 | Stateless DAG execution endpoint | built | P25 |
| F-PRJ-10 | Platform shell, startup and schema bootstrap | built | P01 |
| F-PRJ-11 | Error envelope and request logging | built | P01 |
| F-PRJ-12 | Health and readiness checks | built | P01 |
| F-PRJ-13 | Live execution progress channel | built | P03 |
| F-DOC-01 | Upload validation and type detection | built | P05 |
| F-DOC-02 | Original file storage | built | P05 |
| F-DOC-03 | Single-file upload (standalone and into project) | built | P05 |
| F-DOC-04 | ZIP archive ingestion | built | P06 |
| F-DOC-05 | Folder bulk upload into project | built | P06 |
| F-DOC-06 | PDF text, table, heading and metadata extraction | built | P06 |
| F-DOC-07 | Non-PDF text extraction | built | P06 |
| F-DOC-08 | Background document processing | built | P06 |
| F-DOC-09 | Document list, detail and content download | built | P05 |
| F-DOC-10 | Document deletion | built | P05 |
| F-CHK-01 | Chunking parameters, validation and dispatch | built | P07 |
| F-CHK-02 | Project chunking run (re-chunk and embed) | built | P09 |
| F-CHK-03 | Fixed-size chunking | built | P07 |
| F-CHK-04 | Sentence chunking (legacy) | built | P07 |
| F-CHK-05 | Paragraph chunking (legacy and registry) | built | P07 |
| F-CHK-06 | Recursive chunking (legacy and registry) | built | P07 |
| F-CHK-07 | Heading-based chunking | built | P08 |
| F-CHK-08 | Code-aware chunking | built | P08 |
| F-CHK-09 | Sentence-window chunking | built | P08 |
| F-CHK-10 | Semantic chunking | built | P08 |
| F-CHK-11 | Contextual chunking | built | P08 |
| F-CHK-12 | Chunk preview | built | P08 |
| F-CHK-13 | PDF chunk visualization with highlight boxes | not built (deferred) | L3 |
| F-CHK-14 | Chunk browsing (per document, per project, by id) | built | P09 |
| F-CHK-15 | Raw vector similarity search over chunks | built | P09 |
| F-CHK-16 | Pipeline splitter node execution | built | P25 |
| F-EMB-01 | Embedder factory and provider selection | partly | P04 |
| F-EMB-02 | OpenAI embeddings | built | P04 |
| F-EMB-03 | Cohere embeddings | built | P04 |
| F-EMB-04 | Local sentence-transformer embeddings | built | P04 |
| F-EMB-05 | Project chunk embedding job | built | P09 |
| F-EMB-06 | Embedding model catalogue | built | P04 |
| F-EMB-07 | Embedding recommendation, detail and comparison API | built | P09 |
| F-EMB-08 | Chunk vector column and index | built | P09 |
| F-PRE-01 | Builtin preset seeding | built | P26 |
| F-PRE-02 | Preset listing and detail | built | P26 |
| F-PRE-03 | Apply preset to create a draft pipeline | built | P26 |
| F-PRE-04 | Preset-to-node graph generation | built | P26 |
| F-PRE-05 | Builtin preset library content | built | P26 |
| F-RET-01 | Semantic (vector-only) search | built | P10 |
| F-RET-02 | Keyword (full-text) search | built | P10 |
| F-RET-03 | Hybrid weighted search (vector + keyword) | built | P10 |
| F-RET-04 | MMR diversity retrieval | built | P10 |
| F-RET-05 | Parent-document retrieval | built | P10 |
| F-RET-06 | Sentence-window retrieval | built | P11 |
| F-RET-07 | Contextual compression retrieval | not built (deferred) | L1 |
| F-RET-08 | Self-query retrieval (LLM metadata filter extraction) | not built (deferred) | L1 |
| F-RET-09 | Metadata filter retrieval | built | P10 |
| F-RET-10 | Time-weighted (recency) retrieval | not built (deferred) | L1 |
| F-RET-11 | Ensemble retrieval (RRF over child retrievers) | built | P11 |
| F-RET-12 | Sub-query decomposition retrieval | not built (deferred) | L1 |
| F-RET-13 | Step-back retrieval | not built (deferred) | L1 |
| F-RET-14 | Adaptive (complexity-routed) retrieval | not built (deferred) | L1 |
| F-RET-15 | Corrective retrieval (relevance grading and re-retrieval) | not built (deferred) | L1 |
| F-RET-16 | Document-summary two-stage retrieval | not built (deferred) | L1 |
| F-RET-17 | Retriever strategy registry (lookup by name) | built | P10 |
| F-RRK-01 | Rerank endpoint and provider factory | built | P12 |
| F-RRK-02 | Reciprocal rank fusion (RRF) reranker | built | P12 |
| F-RRK-03 | Cross-encoder reranker | built | P12 |
| F-RRK-04 | Cohere rerank | not built (deferred) | L2 |
| F-RRK-05 | BGE reranker | built | P12 |
| F-RRK-06 | FlashRank reranker (with BM25 fallback) | partly | P12 |
| F-RRK-07 | LLM pointwise reranker | built | P12 |
| F-RRK-08 | Listwise LLM reranker (sliding window) | built | P12 |
| F-RRK-09 | Pairwise LLM reranker | not built (deferred) | L2 |
| F-RRK-10 | Lost-in-the-middle reordering | built | P12 |
| F-RRK-11 | Diversity (MMR) reranker | built | P12 |
| F-RRK-12 | Contextual reranker wrapper | built | P12 |
| F-RRK-13 | Cascade reranker | built | P12 |
| F-QRY-01 | Query retrieval endpoint | built | P11 |
| F-QRY-02 | Query enrichment metrics endpoint | built | P11 |
| F-QRY-03 | Pipeline test endpoint (retrieve, rerank, generate, judge) | built | P13 |
| F-QRY-04 | LLM text generation and embedding service | built | P04 |
| F-QRY-05 | Multi-query augmentation | built | P11 |
| F-QRY-06 | HyDE augmentation | built | P11 |
| F-QRY-07 | LLM query expansion augmentation | built | P11 |
| F-PIP-01 | Pipeline DAG execution engine | built | P25 |
| F-PIP-02 | Loader node (PDF text extraction) | built | P25 |
| F-PIP-03 | LLM node | built | P25 |
| F-PIP-04 | Splitter node | built | P25 |
| F-PIP-05 | Embedder node | built | P25 |
| F-PIP-06 | Retriever node | built | P25 |
| F-PIP-07 | Reranker node | built | P25 |
| F-PIP-08 | Placeholder node types (pass-through stubs) | built | P24 |
| F-PIP-09 | Pipeline execute endpoint | built | P25 |
| F-PIP-10 | Execution checkpointing | built | P25 |
| F-EVL-01 | Faithfulness metric | built | P14 |
| F-EVL-02 | Answer relevancy metric | built | P14 |
| F-EVL-03 | Context precision metric | built | P14 |
| F-EVL-04 | Context recall metric | built | P14 |
| F-EVL-05 | Hit rate at k metric | built | P14 |
| F-EVL-06 | Mean reciprocal rank metric | built | P14 |
| F-EVL-07 | Stateless evaluate and batch endpoints | built | P14 |
| F-EVL-08 | Chunk quality scoring | built | P14 |
| F-EVL-09 | Evaluation run records (create, list, results, delete) | built | P18 |
| F-EVL-10 | Offline retrieval comparison script | built | P17 |
| F-EVL-11 | LLM answer judge (pipeline test) | built | P13 |
| F-CST-01 | Ingestion cost estimate | built | P15 |
| F-CST-02 | Per-query cost estimate | built | P15 |
| F-CST-03 | Configuration cost comparison | built | P15 |
| F-CST-04 | Pricing catalogue | built | P15 |
| F-CST-05 | Pipeline graph cost heuristic | built | P15, P24 |
| F-EXP-01 | Code export as file map | built | P27 |
| F-EXP-02 | Code export as ZIP download | built | P27 |
| F-EXP-03 | Docker bundle export | built | P27 |
| F-EXP-04 | Generated RAG application runtime | built | P27 |
| F-EXP-05 | Generated app configuration mapping | built | P27 |
| F-ANL-01 | Text extraction for analysis | built | P06 |
| F-ANL-02 | Content-signal fingerprint (20 signals) | built | P19 |
| F-ANL-03 | Document-type classification | built | P19 |
| F-ANL-04 | Analyzer chunking decision tree | built | P19 |
| F-ANL-05 | Analysis result and analysis endpoints | built | P19 |
| F-ANL-06 | LLM corpus profiler | built | P21 |
| F-REC-01 | Chunking stage selection | built | P20 |
| F-REC-02 | Chunking augmentations | built | P20 |
| F-REC-03 | Retrieval stage selection | built | P20 |
| F-REC-04 | Reranking stage selection | built | P20 |
| F-REC-05 | Embedding model selection | built | P20 |
| F-REC-06 | Recommendation confidence scoring | built | P20, P22 |
| F-REC-07 | Why-not explanations and summary | built | P20 |
| F-REC-08 | Requirements-driven decision engine | built | P20 |
| F-REC-09 | LLM pipeline selector | built | P21 |
| F-GDE-01 | Strategy knowledge base (39 entries) | built | P23 |
| F-GDE-02 | Strategy list, detail, pairs and compare API | built | P23 |
| F-GDE-03 | Strategy search and filter | built | P23 |
| F-GDE-04 | Decision-tree browser | built | P23 |
| F-SUG-01 | Document profiler | built | P19 |
| F-SUG-02 | Profiler document-type classification | built | P19 |
| F-SUG-03 | Base strategy rules and alternatives | built | P20 |
| F-SUG-04 | Profile-based modifiers | built | P20 |
| F-SUG-05 | LLM explanation of a recommendation | built | P21 |
| F-SUG-06 | Suggestion HTTP endpoints | built | P20 |
| F-UI-01 | Application shell (root layout, error boundary, toasts, page transition) | partly | P28 |
| F-UI-02 | Global navigation bar | built | P28 |
| F-UI-03 | Not-found page | built | P28 |
| F-UI-04 | Landing quick single-file analysis | built | P31 |
| F-UI-05 | Landing marketing content | built | P31 |
| F-UI-06 | Dashboard stats and recent active projects | built | P29 |
| F-UI-07 | Projects list with Active/Archived tabs | built | P29 |
| F-UI-08 | Create project with starting template | built | P29 |
| F-UI-09 | Project row actions (archive, unarchive, delete) | built | P29 |
| F-UI-10 | Project detail header, archive and delete | built | P30 |
| F-UI-11 | Project file upload (single file, ZIP, folder) | built | P30 |
| F-UI-12 | Project file list and file removal | built | P30 |
| F-UI-13 | Project content profile card | built | P30 |
| F-UI-14 | Project AI deep analysis | built | P30 |
| F-UI-15 | Project pipeline recommendation diagram and build handoff | built | P30 |
| F-UI-16 | Project query testing | built | P30 |
| F-UI-17 | Project corpus configuration display | built | P30 |
| F-UI-18 | Project chunk visualizer shortcut | not built (deferred) | L3 |
| F-UI-19 | Project loading and not-found states | built | P30 |
| F-UI-20 | Chunk analyzer input routing (single file vs corpus) | built | P31 |
| F-UI-21 | Corpus analysis result view | built | P31 |
| F-UI-22 | Save analysis as project | built | P31 |
| F-UI-23 | Analysis result overlay (single document) | built | P31 |
| F-UI-24 | File upload zone (shared widget) | built | P29 |
| F-UI-25 | Strategy guide: browse, search, filter, compare | built | P32 |
| F-UI-26 | Strategy detail drawer | built | P32 |
| F-UI-27 | Chunk visualizer page (document load, chunking run, auto-run) | built | P33 |
| F-UI-28 | Chunk configuration panel | built | P33 |
| F-UI-29 | PDF chunk overlay and hit-testing | not built (deferred) | L3 |
| F-UI-30 | Chunk detail panel | built | P33 |
| F-UI-31 | Visualizer hand-off to pipeline builder | built | P33 |
| F-UI-32 | Live chunking preview | built | P33 |
| F-UI-33 | Pipeline builder page shell (name, new pipeline, health, save placement) | built | P34 |
| F-UI-34 | Pipeline save | built | P35 |
| F-UI-35 | Recommendation-to-canvas loader | built | P36 |
| F-UI-36 | Canvas drag-and-drop from palette | built | P34 |
| F-UI-37 | Node palette with search | built | P34 |
| F-UI-38 | Connection rules | built | P34 |
| F-UI-39 | Canvas selection, fit view, minimap and controls | built | P34 |
| F-UI-40 | Undo, redo and clear canvas | built | P34 |
| F-UI-41 | Node renderer and technique list | built | P34 |
| F-UI-42 | Technique add, enable, primary and remove | built | P34 |
| F-UI-43 | Configuration panel shell and node output preview | built | P35 |
| F-UI-44 | Configuration: document upload | built | P35 |
| F-UI-45 | Configuration: chunking | built | P35 |
| F-UI-46 | Configuration: embedding | built | P35 |
| F-UI-47 | Configuration: vector store | partly | P35 |
| F-UI-48 | Configuration: retriever | built | P35 |
| F-UI-49 | Configuration: reranker | built | P35 |
| F-UI-50 | Configuration: LLM generation | built | P35 |
| F-UI-51 | Run pipeline (save, ordered execution, progress, results) | built | P35 |
| F-UI-52 | Code export dialog | built | P36 |
| F-UI-53 | Pipeline wizard (guided recommendation) | built | P36 |
| F-UI-54 | Pipeline health indicator | built | P35 |
| F-UI-55 | Pipeline tester panel and auto-validation | built | P36 |
| F-UI-56 | Smart default badges | built | P35 |
| F-UI-57 | Pipeline cost estimate (footer chip and popover) | built | P36 |
| X-AUTH-01 | Email/password auth, JWT session cookie, per-owner scoping, admin role | built | P02 |
| X-BEN-01 | Sample corpus + curated golden set with span-level relevance | built | P16 |
| X-BEN-02 | Synthetic golden-set generator | built | P16 |
| X-BEN-03 | Benchmark sweep harness (CLI + API + UI) | built | P17, P18, P37 |
| X-BEN-04 | Recommender calibration against measured winners | built | P22 |
| X-BEN-05 | Contextual-chunking A/B | built | P22 |
| X-CT-01 | OpenAPI contract: typed generated FE client + drift check | built | P28 |
| X-DEMO-01 | One-command Docker stack with seeded demo user, corpus and results | built | P38 |
| X-JOB-01 | Durable, restart-safe job queue with retries, progress and cancel | built | P03 |
| X-OFF-01 | Offline deterministic providers: `hash` embedder and `fake` LLM | built | P04 |
| X-RL-01 | Enforced per-user rate limit on model-calling endpoints | built | P02 |
| X-TRC-01 | Per-stage run trace: timings, provider, model, tokens, cost | built | P11 |

## Partly built

- **F-EMB-01**: There is no Voyage provider. A model the build cannot run is refused with an error that names its provider.
- **F-RRK-06**: The FlashRank model is not built. The name `flashrank` runs the BM25 reranker, and the response says `bm25` (decision D24).
- **F-UI-01**: The root layout, the page error screen and the toasts are built. The short fade-in between pages is not.
- **F-UI-47**: pgvector is the only vector store. The settings of other providers are not built.

## Built, with a limit to know

- **F-PRJ-03**: The pipeline tester offers the suggestions. The project query form does not.
- **F-PRJ-07**: In the API. The pipeline builder does not offer single-node runs.
- **F-DOC-04**: A ZIP inside a ZIP is skipped and reported.
- **F-DOC-07**: Legacy `.doc` files are rejected. There is no OCR (decision D22).
- **F-EMB-02**: Tested with mocked HTTP only. It was never run against the real service.
- **F-EMB-03**: Tested with mocked HTTP only. It was never run against the real service.
- **F-RRK-05**: Needs the `local` extra. It was never measured in a benchmark.
- **F-PIP-08**: Node types without an executor are refused at validation. They do not pass data through.
- **F-PIP-10**: In the API. The pipeline builder does not offer resume.
- **F-EVL-10**: The benchmark harness replaces the old comparison script.

The hosted LLM providers, like the hosted embedders, were tested with mocked HTTP only.
All tests and all committed measurements use local or offline providers.
