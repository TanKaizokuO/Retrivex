# Found and fixed

Retrivex rebuilds an earlier product. Its specification ends with fifteen problems of that product,
ranked by their effect on users. The first part says what the rebuild does about each. The second
part is about mistakes the rebuild made itself and that review or measurement found.

A test is written as the file, two colons and the name. It fails if the fix is undone, as far as it
goes; where a fix is partial or a part was left out, that is said.

## The fifteen problems of the earlier product

### 1. No sign-in and no project ownership

- **Then:** any caller could read, change or delete everything and spend the model budget.
- **Now:** email and password sign-in. Every row has an owner, and another user's ID answers 404.
  A short, fixed list of routes is public. Model-calling routes are rate limited.
- **Tests:** `backend/tests/unit/test_docs_sync.py::test_only_the_listed_routes_are_public`,
  `backend/tests/integration/test_documents.py::test_other_users_documents_are_404`,
  `backend/tests/integration/test_auth.py::test_101st_call_in_a_minute_is_429`
- **Limit:** the rate limit is kept in memory in each API process.

### 2. Pipeline retrieval ignored the embedder and the reranker

- **Then:** a pipeline run with the default retrieval method returned nothing, and the embedder's
  output was not used.
- **Now:** the server runs the pipeline as a graph. Each retriever searches the vectors of its
  embedder's model, and a reranker node reorders its results.
- **Tests:**
  `backend/tests/integration/test_pipeline_runs.py::test_every_retriever_runs_a_linear_pipeline`,
  `backend/tests/integration/test_pipeline_runs.py::test_each_retriever_uses_the_model_of_its_embedder`,
  `backend/tests/integration/test_pipeline_runs.py::test_a_failing_reranker_stops_only_its_branch`

### 3. Vectors could only have 1536 dimensions

- **Then:** five built-in presets could not store their embeddings.
- **Now:** each vector is stored with its model and size. Vectors of different sizes live side by
  side.
- **Tests:**
  `backend/tests/integration/test_chunk_run.py::test_a_768_dimension_model_is_stored_next_to_the_384_one`,
  `backend/tests/unit/test_chunking_service.py::test_ann_index_only_for_dimensions_that_have_one`
- **Limit:** above 2,000 dimensions there is no index and every search is exact.

### 4. Chunking hung when the overlap was at least the chunk size

- **Then:** one request could hang a worker and grow memory without bound.
- **Now:** an overlap above half of the chunk size is refused.
- **Tests:**
  `backend/tests/unit/chunking/test_basic_chunkers.py::test_overlap_equal_to_size_is_rejected`,
  `backend/tests/unit/chunking/test_basic_chunkers.py::test_largest_allowed_overlap_terminates`,
  `backend/tests/integration/test_preview.py::test_overlap_equal_to_size_is_rejected_fast`

### 5. Chunking systems that disagreed, and recommended names that could not run

- **Then:** two dispatch systems and four recommenders; some recommended names had no code.
- **Now:** one registry. A recommendation can only name a technique that the registry can run.
- **Tests:**
  `backend/tests/unit/test_vocabulary.py::test_recommender_techniques_execute_as_an_available_registry_entry`,
  `backend/tests/unit/test_pipeline_validate.py::test_primary_technique_must_be_a_runnable_registry_id`

### 6. Failures were shown as success

- **Then:** a failed save showed "Saved", metric errors scored 0.0, and augmentation returned its
  own instruction text as a query.
- **Now:** results carry an explicit status and error. "Saved" is shown only after the server has
  stored the change.
- **Tests:**
  `frontend/src/components/builder/save-button.test.tsx::keeps the edits and never says Saved when the save fails`,
  `backend/tests/unit/test_augment.py::test_an_llm_failure_is_reported_and_keeps_the_original_query`,
  `backend/tests/unit/test_metrics.py::test_metric_that_raises_is_an_error_not_zero`,
  `backend/tests/integration/test_ingest_jobs.py::test_batch_reports_the_failed_file_and_stores_the_rest`,
  `backend/tests/integration/test_ai_analyze.py::test_validate_without_anything_to_test`

### 7. Pipeline runs were not durable or asynchronous

- **Then:** queued runs never progressed and the browser drove some runs node by node.
- **Now:** a job queue in PostgreSQL with leases, retries, cancel, resume and a progress stream.
- **Tests:** `backend/tests/integration/test_jobs.py::test_stale_running_job_is_requeued`,
  `backend/tests/integration/test_pipeline_runs.py::test_a_run_whose_worker_dies_fails_and_the_old_claim_writes_nothing`,
  `backend/tests/integration/test_job_events.py::test_sse_progress_then_completed`,
  `backend/tests/integration/test_worker_stop.py::test_sigterm_stops_the_worker_process_and_requeues`
- **Limit:** a worker that is killed, not stopped, leaves its job until the lease expires, and a job
  with one attempt then fails.

### 8. Evaluation could not run from start to end

- **Then:** runs stayed pending because no code ran them, and some metrics were wrong.
- **Now:** evaluations run as jobs and store results. An empty answer is skipped, not scored 1.0.
- **Tests:**
  `backend/tests/integration/test_evaluation_runs.py::test_evaluation_on_sample_project_completes_with_results`,
  `backend/tests/unit/test_metrics.py::test_faithfulness_empty_answer_is_skipped_not_one`,
  `backend/tests/unit/test_metrics.py::test_average_precision_worked_example`

### 9. Ingestion had no failure state and lost content without saying so

- **Then:** failed documents were invisible, ZIP entries past 100 were dropped, and `.doc` files
  gave garbage.
- **Now:** a document that fails says so with a reason. Skipped ZIP entries are listed. A file
  whose content does not match its type is refused. `.doc` is rejected.
- **Tests:**
  `backend/tests/integration/test_ingest_jobs.py::test_corrupt_docx_gives_status_failed_with_an_error`,
  `backend/tests/integration/test_ingest_jobs.py::test_zip_entry_limit_reports_the_extra_entries`,
  `backend/tests/integration/test_documents.py::test_legacy_doc_is_415`,
  `backend/tests/integration/test_documents.py::test_fake_pdf_is_rejected_and_nothing_is_stored`
- **Not built:** reading `.doc` files, and OCR for scanned pages.

### 10. Analysis misread PDFs and could recommend the wrong chunking

- **Then:** line breaks were lost, so most PDFs looked like code; a text without signals got the
  wrong default; the real size of the corpus and the budget were ignored.
- **Now:** extraction keeps lines and blocks, a text without signals is called insufficient, and
  the real size and budget are used.
- **Tests:** `backend/tests/unit/test_extract.py::test_pdf_text_keeps_line_and_block_breaks`,
  `backend/tests/unit/test_decision.py::test_empty_signals_are_insufficient_text`,
  `backend/tests/unit/test_analysis.py::test_corpus_uses_real_size_priority_and_budget`
- **Limit:** these fix the input to the rules. Whether the rules then choose well is measured, and
  they are not shown to beat the fixed default ([heldout-report.md](heldout-report.md)).

### 11. Most preset options and retrieval methods did nothing

- **Then:** 11 of 17 retrieval methods could not be reached, and the documented BM25 reranker did
  not exist.
- **Now:** every method listed as available runs, every built-in preset runs on the sample
  documents, and BM25 reranking exists.
- **Tests:**
  `backend/tests/integration/test_presets_api.py::test_every_preset_runs_on_the_sample_corpus`,
  `backend/tests/integration/test_query_api.py::test_enriched_honours_every_method_and_augmentation`,
  `backend/tests/unit/test_rerankers.py::test_bm25_puts_the_relevant_document_first`
- **Partly:** eight retrieval methods that need a language model, and the Cohere and pairwise
  rerankers, are deferred and shown as not available ([features.md](features.md)). Each preset
  lists what it leaves out.

### 12. Exported applications did not run

- **Then:** the generated chunker failed on every call, the compose file was not valid and an
  import was missing.
- **Now:** a test unpacks an export, ingests text and asks it a question. The export contains the
  same chunking and retrieval code as the server.
- **Tests:** `backend/tests/integration/test_export.py::test_exported_project_ingests_and_answers`,
  `backend/tests/unit/test_export.py::test_generated_python_has_no_errors`,
  `backend/tests/unit/test_export.py::test_docker_files`
- **Limit:** the exported Docker image is not built by any test. Whether the compose file parses is
  checked only on a machine with Docker.

### 13. Data crossed projects, and a request could read any file

- **Then:** one retrieval method searched all projects, and the pipeline loader opened any path in
  the request.
- **Now:** a pipeline source takes the IDs of the project's documents and no path.
- **Tests:** `backend/tests/unit/test_pipeline_validate.py::test_refused_configs`,
  `backend/tests/integration/test_pipeline_runs.py::test_listed_documents_of_another_user_are_refused`
- **Not built:** document-summary retrieval, the method that searched all projects (F-RET-16).

### 14. Main screens were broken or lost data

- **Then:** the wizard made no graph, the code export showed an object, a project query searched
  one file, the cost estimate was not shown, and hand-offs between pages used browser storage.
- **Now:** the wizard builds a graph, the export lists its files, a question searches all files,
  the cost is shown under the builder, and hand-offs are draft pipelines stored on the server.
- **Tests:** `frontend/src/components/builder/assist.test.tsx::makes six nodes without a reranker`,
  `frontend/src/components/builder/assist.test.tsx::lists every file and shows the chosen one`,
  `frontend/src/components/project/query-panel.test.tsx::asks all files on Enter`,
  `frontend/src/components/builder/assist.test.tsx::comes from the check and follows the monthly count`,
  `frontend/src/components/analysis/analysis.test.tsx::saves first and then builds a pipeline from the recommendation`

### 15. The database schema had no migration path

- **Then:** tables were created at start-up, and new columns never reached an existing database.
- **Now:** numbered Alembic migrations are the only way the schema changes. A test compares the
  migrated database with the models.
- **Tests:**
  `backend/tests/integration/test_pipelines_crud.py::test_migration_0008_downgrades_and_upgrades`,
  `backend/tests/integration/test_health.py::test_migrations_applied`

## Found in our own rebuild

The details and measurements are in the [build log](build-log.md), under the review round named in
each heading (R1 to R4, then the rounds A, B and F).

### Keyword search in PostgreSQL required every word (R1)

The database search matched a chunk only if it held all the words of the question. On 75 questions
52 returned nothing: MRR@10 was 0.260, against 0.784 for the in-memory search that the benchmark
used. Matching any word gave 0.753. The lesson: the benchmark had measured a search the product
did not run.

Test:
`backend/tests/integration/test_retrieval_pg.py::test_keyword_search_matches_any_term_on_the_postgres_backend`

### The recommender's reranker made results worse (R1)

With the local embedding model, BM25 reranking lowered MRR@10 for every retriever (hybrid: 0.884
to 0.811). The recommender added it by rule, and did worse than a randomly chosen configuration.
The rules were changed after this (R4). The held-out test still does not show that they beat the
fixed default ([heldout-report.md](heldout-report.md)).

Test: `backend/tests/unit/test_recommend.py::test_after_a_neural_embedder_there_is_no_reranker`

### MMR was compared with itself (R1)

MMR picks varied results out of a set of candidates. In the sweep the set was often as small as the
number returned, so a reranker got the same chunks as from semantic search. The candidate set is
now larger, and the report marks groups where the two cannot differ.

Test:
`backend/tests/unit/test_benchmark_validity.py::test_mmr_hands_a_reranker_a_different_set_from_semantic`

### Uploads were read before the sign-in check (R2)

The web framework reads and stores a whole upload before it looks at who sent it. A middleware now
refuses first: a 130 MB upload without a session gets 401 with no byte of the body sent.

Test:
`backend/tests/unit/test_body_limit.py::test_upload_without_a_session_is_refused_before_the_body_is_read`

### Parsing a file had no limits (R2)

A file could keep the parser busy or fill the memory of the API process. Each file is now read in
its own process with a time, memory and output limit.

Tests: `backend/tests/unit/test_isolated.py::test_a_slow_file_is_stopped_at_the_timeout`,
`backend/tests/unit/test_isolated.py::test_a_file_over_the_memory_cap_is_stopped`

### An old worker could overwrite a newer one (R2)

The parallel loops of one worker claimed jobs under the same name, so a claim that had been given
up could still finish the job. Every claim now has its own token, and each write names it.

Test:
`backend/tests/integration/test_job_leases.py::test_a_claim_that_lost_its_lease_cannot_finish_the_job_of_its_sibling`

### A 755-byte archive took 1.6 GB of memory (review B2)

A bzip2 entry in a ZIP was unpacked without a bound; the API process grew by 1,597 MB. Only stored
and deflated entries are read now, and other entries are reported as skipped.

Tests:
`backend/tests/integration/test_extraction_limits.py::test_bzip2_and_lzma_entries_are_reported_as_skipped`,
`backend/tests/unit/test_archive.py::test_zip_bomb_declared_small_but_actually_large_stops_at_the_limit`

### One document could freeze the API (fix round after review A)

Text patterns for finding code and dialogue took quadratic time or worse: 3,000 spaces could stall
the server for seconds. The patterns were rewritten and compared with the old ones on 1,000,000
random strings, with no difference in results.

Tests:
`backend/tests/unit/test_analysis_regexes.py::test_adversarial_input_is_analysed_quickly`,
`backend/tests/unit/chunking/test_limits.py::test_long_definition_like_line_is_matched_in_linear_time`

### Database errors quoted document text (R3)

An error from the database repeats the values of the statement, which can be the text of a
document. Those errors went to logs and job records. Both now keep the error type and the place in
the code, not the message.

Tests: `backend/tests/unit/test_safe_errors.py::test_logged_database_error_has_no_values`,
`backend/tests/unit/test_safe_errors.py::test_engine_hides_bound_parameters`

### Retries of paid calls were not counted (review B3)

The spending limits counted requests, not the retries behind them. Every send to a paid provider is
now charged just before it goes, and a retry over the cap is not sent.

Test:
`backend/tests/integration/test_spending_limits.py::test_a_retry_counts_against_both_limits`

### One user could stall everyone (review B4)

Requests held a database connection while they waited for slow work, and one user could occupy
every child process. With one user sending large analyses, another user's smallest request had a
median of 15.5 s; after the fixes it was 10 ms.

Tests:
`backend/tests/integration/test_contention.py::test_requests_waiting_for_a_compute_slot_hold_no_connection`,
`backend/tests/unit/test_compute_turns.py::test_one_user_has_one_child_at_a_time`

### A planted cookie could sign a user into another account (review F1)

A second session cookie, planted by someone else, could leave a signed-in user working in that
person's account. The web server now sends no session when two cookies disagree.

Test:
`frontend/src/server/api-proxy.test.ts::sends no session when two cookies disagree: one of them was planted`

### A save could overwrite changes made elsewhere (review F3a)

The builder saved its copy of a pipeline without saying which version it had loaded. A save now
names the version, and the server refuses it if the stored one is newer.

Test:
`backend/tests/integration/test_pipelines_crud.py::test_an_expected_version_that_is_not_the_stored_one_saves_nothing`
