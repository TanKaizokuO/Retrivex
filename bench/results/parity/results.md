# Postgres against in-memory search

- Commit 6edf82a, generated 2026-12-23T21:13:24+00:00.
- Embeddings {'retrivex-hash-384': 'retrivex'}; labels agent-curated (not human labels).
- 75 answerable questions, 66 chunks, top 10, hybrid alpha 0.7.
- Questions with no keyword result: {'memory': 0, 'postgres': 0}.

| strategy | backend | mrr@10 | recall@10 | hit@10 |
|---|---|---|---|---|
| keyword | memory | 0.784 | 0.973 | 0.973 |
| keyword | postgres | 0.753 | 0.987 | 0.987 |
| hybrid | memory | 0.670 | 0.853 | 0.853 |
| hybrid | postgres | 0.674 | 0.847 | 0.853 |
