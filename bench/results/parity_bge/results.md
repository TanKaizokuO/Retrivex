# Postgres against in-memory search

- Commit ae2a332, generated 2026-12-24T08:14:43+00:00.
- Embeddings {'BAAI/bge-small-en-v1.5': 'local'}; labels agent-curated (not human labels).
- 75 answerable questions, 66 chunks, top 10, hybrid alpha 0.7.
- Questions with no keyword result: {'memory': 0, 'postgres': 0}.

| strategy | backend | mrr@10 | recall@10 | hit@10 |
|---|---|---|---|---|
| keyword | memory | 0.784 | 0.973 | 0.973 |
| keyword | postgres | 0.769 | 0.987 | 0.987 |
| hybrid | memory | 0.876 | 0.987 | 0.987 |
| hybrid | postgres | 0.866 | 0.987 | 0.987 |
