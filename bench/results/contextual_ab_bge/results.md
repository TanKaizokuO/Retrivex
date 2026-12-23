# Benchmark sweep: contextual_ab

- Cells: 12 (12 ok, 0 failed)
- Documents: 9 (21,663 extracted characters)
- Golden set: 80 items (75 answerable, 5 unanswerable; 80 curated, 0 synthetic). Labels are agent-curated (not human labels).
- Relevance: a chunk is relevant when it overlaps an evidence span by at least 50% of the span.
- Embeddings: BAAI/bge-small-en-v1.5 (local)
- LLM provider: fake (fake); LLM rerankers are only as good as it is.
- Seed 42, commit a80e198, generated 2026-12-23T13:00:26+00:00.

Metrics average the answerable items only; an item no chunk of a cell can satisfy counts as 0 (column `unreach.`). Unanswerable questions are scored apart: `unans. top-1` is the mean top-1 score of the final ranking (scores of different retrievers and rerankers are not on one scale). Latency is retrieval plus reranking per query, without the query embedding. Cost is the estimated ingest cost plus 1,000 queries; rerankers are priced at a flat $0.001 per query (cost model of P15), so offline cells are not what a real run costs.

## Results sorted by MRR@10

| # | id | chunker | retriever | reranker | hit@1 | hit@3 | hit@5 | hit@10 | hit@20 | MRR@10 | nDCG@10 | R@5 | p50 ms | p95 ms | chunks | avg chars | unreach. | unans. top-1 | cost |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `b63f78a4` | recursive-512/50 | hybrid(a=0.7) | none | 0.800 | 0.947 | 0.973 | 0.987 | 0.987 | 0.876 | 0.894 | 0.973 | 0.49 | 0.75 | 66 | 366 | 0 | 0.979 | $0.0000 |
| 2 | `4d23e166` | recursive-512/50 | semantic | none | 0.733 | 0.893 | 0.960 | 0.987 | 0.987 | 0.827 | 0.850 | 0.933 | 0.28 | 0.29 | 66 | 366 | 0 | 1.000 | $0.0000 |
| 3 | `7052008d` | contextual(recursive)-512/50 | hybrid(a=0.7) | none | 0.693 | 0.920 | 0.947 | 1.000 | 1.000 | 0.797 | 0.837 | 0.947 | 0.52 | 0.72 | 66 | 366 | 0 | 0.929 | $0.0000 |
| 4 | `ec347224` | contextual(recursive)-512/50 | keyword | none | 0.680 | 0.867 | 0.920 | 0.987 | 1.000 | 0.787 | 0.821 | 0.907 | 0.25 | 0.43 | 66 | 366 | 0 | 1.000 | $0.0000 |
| 5 | `cf22586a` | recursive-512/50 | keyword | none | 0.680 | 0.853 | 0.920 | 0.973 | 0.973 | 0.784 | 0.813 | 0.907 | 0.24 | 0.39 | 66 | 366 | 0 | 1.000 | $0.0000 |
| 6 | `7ccc8946` | recursive-512/50 | hybrid(a=0.7) | bm25 | 0.627 | 0.880 | 0.920 | 0.987 | 0.987 | 0.762 | 0.803 | 0.907 | 2.21 | 2.48 | 66 | 366 | 0 | 7.358 | $1.0000 |
| 7 | `ba503b09` | contextual(recursive)-512/50 | hybrid(a=0.7) | bm25 | 0.613 | 0.893 | 0.960 | 0.987 | 1.000 | 0.759 | 0.802 | 0.947 | 2.57 | 2.90 | 66 | 366 | 0 | 7.708 | $1.0000 |
| 8 | `94fb7372` | contextual(recursive)-512/50 | keyword | bm25 | 0.600 | 0.880 | 0.933 | 0.987 | 0.987 | 0.749 | 0.796 | 0.920 | 1.73 | 2.73 | 66 | 366 | 0 | 7.259 | $1.0000 |
| 9 | `5f54eaea` | contextual(recursive)-512/50 | semantic | bm25 | 0.600 | 0.880 | 0.960 | 0.987 | 1.000 | 0.748 | 0.795 | 0.947 | 2.19 | 2.63 | 66 | 366 | 0 | 7.683 | $1.0000 |
| 10 | `c73cbbb5` | recursive-512/50 | keyword | bm25 | 0.600 | 0.867 | 0.920 | 0.973 | 0.973 | 0.744 | 0.789 | 0.900 | 1.52 | 2.45 | 66 | 366 | 0 | 5.407 | $1.0000 |
| 11 | `0546c69d` | recursive-512/50 | semantic | bm25 | 0.600 | 0.880 | 0.920 | 0.973 | 0.987 | 0.743 | 0.786 | 0.907 | 2.31 | 3.55 | 66 | 366 | 0 | 7.378 | $1.0000 |
| 12 | `1fcd0c09` | contextual(recursive)-512/50 | semantic | none | 0.573 | 0.813 | 0.853 | 0.960 | 1.000 | 0.712 | 0.764 | 0.847 | 0.32 | 0.34 | 66 | 366 | 0 | 1.000 | $0.0000 |

## Best per metric

- **hit@1**: 0.800 by `b63f78a4` (recursive-512/50 · BAAI/bge-small-en-v1.5 · hybrid(a=0.7) · none)
- **hit@3**: 0.947 by `b63f78a4` (recursive-512/50 · BAAI/bge-small-en-v1.5 · hybrid(a=0.7) · none)
- **hit@5**: 0.973 by `b63f78a4` (recursive-512/50 · BAAI/bge-small-en-v1.5 · hybrid(a=0.7) · none)
- **hit@10**: 1.000 by `7052008d` (contextual(recursive)-512/50 · BAAI/bge-small-en-v1.5 · hybrid(a=0.7) · none)
- **hit@20**: 1.000 by `7052008d` (contextual(recursive)-512/50 · BAAI/bge-small-en-v1.5 · hybrid(a=0.7) · none)
- **mrr@10**: 0.876 by `b63f78a4` (recursive-512/50 · BAAI/bge-small-en-v1.5 · hybrid(a=0.7) · none)
- **ndcg@10**: 0.894 by `b63f78a4` (recursive-512/50 · BAAI/bge-small-en-v1.5 · hybrid(a=0.7) · none)
- **recall@5**: 0.973 by `b63f78a4` (recursive-512/50 · BAAI/bge-small-en-v1.5 · hybrid(a=0.7) · none)
- **recall@20**: 1.000 by `7052008d` (contextual(recursive)-512/50 · BAAI/bge-small-en-v1.5 · hybrid(a=0.7) · none)

## Pareto front: MRR@10 against estimated cost

| id | cell | MRR@10 | cost |
|---|---|---|---|
| `b63f78a4` | recursive-512/50 · BAAI/bge-small-en-v1.5 · hybrid(a=0.7) · none | 0.876 | $0.0000 |

## Best cell by group: `b63f78a4`

| group | items | hit@5 | MRR@10 |
|---|---|---|---|
| code | 15 | 0.933 | 0.667 |
| policy | 19 | 1.000 | 0.965 |
| support | 16 | 0.938 | 0.875 |
| technical | 25 | 1.000 | 0.933 |

## Contextual A/B

**This A/B cannot discriminate.** Every baseline arm misses fewer than 5 of 75 questions at 20 without context (marked †), so one or two questions swing the relative figure widely. The index has 66 chunks and the top 20 is 30% of it. No significance test was run; no figure here establishes that contextual chunking helps or hurts.

75 answerable questions, 9 documents. Relative reduction is positive when contextual chunking fails less; recall@5 and MRR@10 are shown because they have more room to move than recall@20.

| retriever | reranker | failure@20 plain | failure@20 contextual | relative reduction | questions missed@20 plain → contextual | recall@5 plain → contextual | MRR@10 plain → contextual |
|---|---|---|---|---|---|---|---|
| semantic | none † | 1.3% | 0.0% | +100% | 1.0 → 0.0 | 0.933 → 0.847 | 0.827 → 0.712 |
| semantic | bm25 † | 1.3% | 0.0% | +100% | 1.0 → 0.0 | 0.907 → 0.947 | 0.743 → 0.748 |
| keyword | none † | 2.7% | 0.0% | +100% | 2.0 → 0.0 | 0.907 → 0.907 | 0.784 → 0.787 |
| keyword | bm25 † | 2.7% | 1.3% | +50% | 2.0 → 1.0 | 0.900 → 0.920 | 0.744 → 0.749 |
| hybrid(a=0.7) | none † | 1.3% | 0.0% | +100% | 1.0 → 0.0 | 0.973 → 0.947 | 0.876 → 0.797 |
| hybrid(a=0.7) | bm25 † | 1.3% | 0.0% | +100% | 1.0 → 0.0 | 0.907 → 0.947 | 0.762 → 0.759 |

### Failure@20 by group (hybrid arms)

| group | questions | reranker | plain | contextual |
|---|---|---|---|---|
| code | 15 | none | 0.0% | 0.0% |
| policy | 19 | none | 0.0% | 0.0% |
| support | 16 | none | 6.2% | 0.0% |
| technical | 25 | none | 0.0% | 0.0% |
| code | 15 | bm25 | 6.7% | 0.0% |
| policy | 19 | bm25 | 0.0% | 0.0% |
| support | 16 | bm25 | 0.0% | 0.0% |
| technical | 25 | bm25 | 0.0% | 0.0% |

### Next to Anthropic's published reductions

| setup | Anthropic (failure@20 reduction) | this run |
|---|---|---|
| contextual embeddings + contextual BM25 | 49% (5.7% → 2.9%) | +100% (1.3% → 0.0%; 1.0 → 0.0 of 75 questions) |
| the same plus reranking | 67% (5.7% → 1.9%) | +100% (1.3% → 0.0%; 1.0 → 0.0 of 75 questions) |

This is context, not a replication ([source](https://www.anthropic.com/engineering/contextual-retrieval)). The offline context is deterministic (document title, heading path and the section's first sentence), not written by an LLM (chunk context sources: deterministic: 66). The embedder is `BAAI/bge-small-en-v1.5`, run on this machine. The reranker is BM25 and scores the chunk text **without** its context. It receives 40 candidates, not 150.
