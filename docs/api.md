# HTTP API

Generated from the application's routes by `retrivex docs`. Do not edit by hand.

112 routes, 13 of them public. A running API also serves the full request and response schemas at `/api/docs`.

- **Auth.** `public`: no sign-in. `user`: a Bearer token or the session cookie. `admin`: a signed-in administrator. Another user's resource answers 404.
- **Model call.** `yes`: the request counts against the caller's model-call limit before it is served. `if needed`: it counts only when the request needs a model. `no`: the route is not limited. With the offline default providers no call leaves the machine.

## analysis

| method | path | auth | model call | summary |
|---|---|---|---|---|
| POST | `/api/v1/analyze` | user | no | Analyse one uploaded file. |
| POST | `/api/v1/analyze/corpus` | user | no | Analyse several files together (ZIPs are expanded, one analysis per entry). |
| POST | `/api/v1/projects/{project_id}/ai-analyze` | user | yes | Profile the project's documents and choose a pipeline with the language model, as a job. |
| POST | `/api/v1/projects/{project_id}/analyze` | user | no | Analyse the project's documents with its real size, `priority` and `budget`, and store the result on the project. |

## auth

| method | path | auth | model call | summary |
|---|---|---|---|---|
| POST | `/api/v1/auth/login` | public | no | Verify credentials, set the httpOnly `retrivex_session` cookie and return the token too. |
| POST | `/api/v1/auth/logout` | public | no | Clear the session cookie. |
| GET | `/api/v1/auth/me` | user | no | Me |
| POST | `/api/v1/auth/register` | public | no | Create an account (role `user`). |

## benchmarks

| method | path | auth | model call | summary |
|---|---|---|---|---|
| GET | `/api/v1/bench/report` | public | no | Every committed result (public): sweeps, recommender calibrations, contextual A/B, backend parity and the held-out test, each with its embedder, providers and label source. 404 when nothing is committed; a file that cannot be read is named in `unreadable`. |
| GET | `/api/v1/bench/summary` | public | no | The latest committed benchmark results (public). 404 when none are committed. |
| GET | `/api/v1/benchmarks/{benchmark_id}` | user | no | Get benchmark |
| GET | `/api/v1/projects/{project_id}/benchmarks` | user | no | List benchmarks |
| POST | `/api/v1/projects/{project_id}/benchmarks` | user | yes | Queue `benchmark.run`. |

## chunks

| method | path | auth | model call | summary |
|---|---|---|---|---|
| GET | `/api/v1/chunks/{chunk_id}` | user | no | Get chunk |
| GET | `/api/v1/documents/{document_id}/chunks` | user | no | List document chunks |
| POST | `/api/v1/projects/{project_id}/chunk` | user | yes | Queue `project.chunk`: chunk every document (unchanged ones are skipped unless `force`), then embed what is missing. |
| GET | `/api/v1/projects/{project_id}/chunk-status` | user | no | `is_complete` is true only when there are chunks and all of them are embedded. |
| GET | `/api/v1/projects/{project_id}/chunks` | user | no | Ordered by original filename, then `chunk_index`. |
| POST | `/api/v1/projects/{project_id}/chunks/similar` | user | if needed | Nearest stored chunks by cosine similarity (best first) for a text or a raw vector. |

## cost

| method | path | auth | model call | summary |
|---|---|---|---|---|
| POST | `/api/v1/cost/compare` | user | no | One result per config, in input order. |
| POST | `/api/v1/cost/estimate-ingestion` | user | no | Estimate ingestion |
| POST | `/api/v1/cost/estimate-query` | user | no | Estimate query |
| GET | `/api/v1/cost/pricing` | public | no | The embedding and LLM price tables and the rerank price, dated and marked unverified. |

## datasets

| method | path | auth | model call | summary |
|---|---|---|---|---|
| GET | `/api/v1/datasets` | user | no | `project_id` lists that project's datasets; with `include_unassigned` those without a project follow them (both can be run against it). |
| POST | `/api/v1/datasets` | user | no | Create dataset |
| POST | `/api/v1/datasets/import` | user | no | Import a golden JSONL file (`{id, group, question, answer, evidence, doc, source}` per line). |
| DELETE | `/api/v1/datasets/{dataset_id}` | user | no | Delete dataset |
| GET | `/api/v1/datasets/{dataset_id}` | user | no | Get dataset |
| PATCH | `/api/v1/datasets/{dataset_id}` | user | no | Update dataset |
| POST | `/api/v1/projects/{project_id}/datasets/synthesize` | user | yes | Queue `dataset.synthesize`: question and answer pairs with evidence from the project's documents, stored as a `synthetic` dataset (the dataset id is in the job result). |
| GET | `/api/v1/projects/{project_id}/sample-queries` | user | no | Get sample queries |

## documents

| method | path | auth | model call | summary |
|---|---|---|---|---|
| GET | `/api/v1/documents` | user | no | The caller's documents (all projects and standalone), newest first. |
| POST | `/api/v1/documents` | user | no | Standalone upload (project null) or, with `project_id`, into that project. |
| POST | `/api/v1/documents/batch` | user | no | Upload batch |
| POST | `/api/v1/documents/zip` | user | no | Upload zip |
| DELETE | `/api/v1/documents/{document_id}` | user | no | Delete document |
| GET | `/api/v1/documents/{document_id}` | user | no | Get document |
| GET | `/api/v1/documents/{document_id}/content` | user | no | The original bytes as an attachment. |
| POST | `/api/v1/documents/{document_id}/reprocess` | user | no | Retry extraction (for example after a failure): resets the state and queues a new job. |
| GET | `/api/v1/projects/{project_id}/documents` | user | no | List project documents |
| POST | `/api/v1/projects/{project_id}/documents` | user | no | Upload project document |
| POST | `/api/v1/projects/{project_id}/documents/batch` | user | no | Folder / multi-file upload (F-DOC-05); a file that fails is reported, not dropped. |
| POST | `/api/v1/projects/{project_id}/documents/zip` | user | no | Expand a ZIP into one document per member (F-DOC-04); skipped/failed members are listed. |
| DELETE | `/api/v1/projects/{project_id}/files/{file_id}` | user | no | F-PRJ-02: remove a document from its project (deletes it and its stored file). |

## embeddings

| method | path | auth | model call | summary |
|---|---|---|---|---|
| POST | `/api/v1/embeddings/compare` | user | no | The requested entries in the requested order. |
| GET | `/api/v1/embeddings/models` | user | no | List models |
| GET | `/api/v1/embeddings/models/{model_id:path}` | user | no | Get model |
| POST | `/api/v1/embeddings/recommend` | user | no | Models ranked by matching `best_for` tags, then quality tier. |

## evaluate

| method | path | auth | model call | summary |
|---|---|---|---|---|
| POST | `/api/v1/evaluate/chunk-quality` | user | yes | Chunk quality |
| GET | `/api/v1/evaluate/metrics` | user | no | The metric catalogue with what each metric needs. |
| POST | `/api/v1/evaluate/run` | user | yes | Run |
| POST | `/api/v1/evaluate/run/batch` | user | yes | Run batch |

## evaluations

| method | path | auth | model call | summary |
|---|---|---|---|---|
| GET | `/api/v1/evaluations` | user | no | List evaluations |
| POST | `/api/v1/evaluations` | user | yes | Queue `evaluation.run` for `config` (and `comparison_config`) over the dataset. |
| DELETE | `/api/v1/evaluations/{evaluation_id}` | user | no | Delete evaluation |
| GET | `/api/v1/evaluations/{evaluation_id}` | user | no | Get evaluation |
| GET | `/api/v1/evaluations/{evaluation_id}/results` | user | no | Per-item results in creation order (the primary config first, then the comparison). |

## export

| method | path | auth | model call | summary |
|---|---|---|---|---|
| POST | `/api/v1/pipelines/{pipeline_id}/export` | user | no | The saved pipeline as a Python project: path to content. 422 (`reason` `export_unsupported`) for a graph that cannot become an app. |
| POST | `/api/v1/pipelines/{pipeline_id}/export.zip` | user | no | The same files as one ZIP, its entries at the root; the same bytes every time. |
| POST | `/api/v1/pipelines/{pipeline_id}/export/docker` | user | no | `Dockerfile`, `compose.yaml` and `.env.example` of the same project. |

## guide

| method | path | auth | model call | summary |
|---|---|---|---|---|
| GET | `/api/v1/guide/compare` | public | no | Entries side by side. |
| GET | `/api/v1/guide/decision-tree/{category}` | public | no | How to choose a method within a category. |
| GET | `/api/v1/guide/strategies` | public | no | The catalogue, narrowed by category, text search and attribute filters (all combined). |
| GET | `/api/v1/guide/strategies/{strategy_id}` | public | no | One entry, by id or alias. |
| GET | `/api/v1/guide/strategies/{strategy_id}/pairs` | public | no | The entries listed in the strategy's `pairs_with`. |

## health

| method | path | auth | model call | summary |
|---|---|---|---|---|
| GET | `/api/v1/health` | public | no | Liveness: the process is up. |
| GET | `/api/v1/health/ready` | public | no | Readiness: run a real `SELECT 1`; 503 with `database: disconnected` when it fails. |

## jobs

| method | path | auth | model call | summary |
|---|---|---|---|---|
| GET | `/api/v1/jobs` | user | no | The caller's jobs, newest first, optionally filtered by `kind` and `status`. |
| GET | `/api/v1/jobs/{job_id}` | user | no | Get job |
| POST | `/api/v1/jobs/{job_id}/cancel` | user | no | Cancel a queued or running job (idempotent). |
| GET | `/api/v1/jobs/{job_id}/events` | user | no | Server-sent events for one job. |

## pipelines

| method | path | auth | model call | summary |
|---|---|---|---|---|
| POST | `/api/v1/pipeline/execute` | user | yes | Run a graph that is not stored. |
| GET | `/api/v1/pipelines` | user | no | The caller's pipelines, newest first by `updated_at`. |
| POST | `/api/v1/pipelines` | user | no | Create pipeline |
| GET | `/api/v1/pipelines/rules` | user | no | Node types, allowed connections and limits: the same for every user and environment. |
| POST | `/api/v1/pipelines/validate` | user | no | Check a graph without saving it. |
| DELETE | `/api/v1/pipelines/{pipeline_id}` | user | no | Delete the pipeline with its versions, runs and logs. |
| GET | `/api/v1/pipelines/{pipeline_id}` | user | no | Get pipeline |
| PATCH | `/api/v1/pipelines/{pipeline_id}` | user | no | Update pipeline |
| POST | `/api/v1/pipelines/{pipeline_id}/nodes/{node_id}/run` | user | yes | Queue a run of one node of the current version with its ancestors, as a run of mode `node`. |
| GET | `/api/v1/pipelines/{pipeline_id}/runs` | user | no | Newest first. |
| POST | `/api/v1/pipelines/{pipeline_id}/runs` | user | yes | Queue a run of the pipeline's current version. |
| GET | `/api/v1/pipelines/{pipeline_id}/runs/{run_id}` | user | no | Get run |
| POST | `/api/v1/pipelines/{pipeline_id}/runs/{run_id}/resume` | user | yes | Run what a failed or cancelled run did not finish, as a new job on the same run. 409 for a run in any other state, or while the project is being chunked or run. |
| GET | `/api/v1/pipelines/{pipeline_id}/versions` | user | no | Newest first. |
| GET | `/api/v1/pipelines/{pipeline_id}/versions/{number}` | user | no | Get version |

## presets

| method | path | auth | model call | summary |
|---|---|---|---|---|
| GET | `/api/v1/presets` | user | no | By category, then name. |
| POST | `/api/v1/presets/initialize` | admin | no | Insert the builtins, and update those nobody edited from a newer version. |
| GET | `/api/v1/presets/{preset_id}` | user | no | Get preset |
| PATCH | `/api/v1/presets/{preset_id}` | admin | no | Edit a builtin. |
| POST | `/api/v1/presets/{preset_id}/apply` | user | no | Create a draft pipeline from the preset. |

## preview

| method | path | auth | model call | summary |
|---|---|---|---|---|
| POST | `/api/v1/preview/chunking` | user | if needed | Chunks of a text or a stored document, by the chunkers a project run uses; nothing is stored. |

## projects

| method | path | auth | model call | summary |
|---|---|---|---|---|
| GET | `/api/v1/projects` | user | no | The caller's projects, newest first by `updated_at`; `status` must be active\|archived. |
| POST | `/api/v1/projects` | user | no | Create project |
| GET | `/api/v1/projects/stats` | user | no | Totals over all the caller's projects of one status, counted by the database. |
| GET | `/api/v1/projects/templates` | user | no | The templates a project can be created from, `blank` last. |
| DELETE | `/api/v1/projects/{project_id}` | user | no | Cancel the project's jobs, then delete it, its rows (by cascade) and every stored file of its documents. |
| GET | `/api/v1/projects/{project_id}` | user | no | Get project |
| PATCH | `/api/v1/projects/{project_id}` | user | no | Update project |
| POST | `/api/v1/projects/{project_id}/validate` | user | yes | Retrieval self-test as a job: questions cut from the project's own documents are run against it and graded A to D. |

## query

| method | path | auth | model call | summary |
|---|---|---|---|---|
| POST | `/api/v1/projects/{project_id}/chunk-judge` | user | yes | Grade chunks (ids of this project, or `{text, score}` objects) against a query with the language model. |
| POST | `/api/v1/projects/{project_id}/pipeline-test` | user | yes | Retrieve, rerank (when configured), generate a cited answer and judge it, with the trace and total cost. |
| POST | `/api/v1/projects/{project_id}/query` | user | yes | Scored chunks for a query (no generated answer). |
| POST | `/api/v1/projects/{project_id}/query/enriched` | user | yes | The query response plus timings, score statistics and index coverage. |

## recommendation

| method | path | auth | model call | summary |
|---|---|---|---|---|
| POST | `/api/v1/projects/{project_id}/recommend` | user | no | Recommend from the project's analysis and store it in `analysis_result.recommendation`. |
| POST | `/api/v1/recommend` | user | no | A pipeline recommendation from a content profile or from stated requirements. |
| GET | `/api/v1/vocabulary` | user | no | Every technique and node type with whether it can run here, plus enums and defaults. |

## rerank

| method | path | auth | model call | summary |
|---|---|---|---|---|
| POST | `/api/v1/rerank` | user | yes | Rerank caller-supplied documents. |
| GET | `/api/v1/rerank/methods` | user | no | Every rerank method with its status (`available`, `unavailable` or `deferred`), defaults and parameters. |

## suggest

| method | path | auth | model call | summary |
|---|---|---|---|---|
| POST | `/api/v1/suggest/explain` | user | yes | A short prose explanation of a recommendation. |
| POST | `/api/v1/suggest/profile` | user | no | A fast, model-free profile of raw text (at most 500,000 characters; longer is 422). |
| POST | `/api/v1/suggest/recommend` | user | no | A primary recommendation for `text` or a `profile`, and two alternatives for other document types ranked by how relevant they are to the profile. |
