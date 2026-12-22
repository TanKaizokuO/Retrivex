# Benchmark sweep: contextual_ab

- Cells: 12 (12 ok, 0 failed)
- Documents: 9 (21,663 extracted characters)
- Golden set: 80 items (75 answerable, 5 unanswerable; 80 curated, 0 synthetic). Labels are agent-curated (not human labels).
- Relevance: a chunk is relevant when it overlaps an evidence span by at least 50% of the span.
- Embeddings: retrivex-hash-384 (retrivex)
- LLM provider: fake (fake); LLM rerankers are only as good as it is.
- Seed 42, commit b4ab1ae, generated 2026-12-22T09:11:39+00:00.

Metrics average the answerable items only; an item no chunk of a cell can satisfy counts as 0 (column `unreach.`). Unanswerable questions are scored apart: `unans. top-1` is the mean top-1 score of the final ranking (scores of different retrievers and rerankers are not on one scale). Latency is retrieval plus reranking per query, without the query embedding. Cost is the estimated ingest cost plus 1,000 queries; rerankers are priced at a flat $0.001 per query (cost model of P15), so offline cells are not what a real run costs.

## Results sorted by MRR@10

| # | id | chunker | retriever | reranker | hit@1 | hit@3 | hit@5 | hit@10 | hit@20 | MRR@10 | nDCG@10 | R@5 | p50 ms | p95 ms | chunks | avg chars | unreach. | unans. top-1 | cost |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `ca347b1b` | contextual(recursive)-512/50 | keyword | none | 0.680 | 0.867 | 0.920 | 0.987 | 1.000 | 0.787 | 0.821 | 0.907 | 0.21 | 0.35 | 66 | 366 | 0 | 1.000 | $0.0000 |
| 2 | `ffc259af` | recursive-512/50 | keyword | none | 0.680 | 0.853 | 0.920 | 0.973 | 0.973 | 0.784 | 0.813 | 0.907 | 0.20 | 0.42 | 66 | 366 | 0 | 1.000 | $0.0000 |
| 3 | `ffc9dfea` | recursive-512/50 | hybrid(a=0.7) | bm25 | 0.653 | 0.880 | 0.920 | 0.987 | 0.987 | 0.777 | 0.810 | 0.907 | 2.22 | 2.46 | 66 | 366 | 0 | 7.325 | $1.0000 |
| 4 | `7c43a1d8` | contextual(recursive)-512/50 | hybrid(a=0.7) | bm25 | 0.640 | 0.880 | 0.920 | 0.987 | 0.987 | 0.770 | 0.807 | 0.913 | 2.30 | 3.38 | 66 | 366 | 0 | 7.569 | $1.0000 |
| 5 | `aa32e268` | contextual(recursive)-512/50 | keyword | bm25 | 0.600 | 0.880 | 0.933 | 0.987 | 0.987 | 0.749 | 0.796 | 0.920 | 1.73 | 2.59 | 66 | 366 | 0 | 7.259 | $1.0000 |
| 6 | `cb59d4ee` | recursive-512/50 | keyword | bm25 | 0.600 | 0.867 | 0.920 | 0.973 | 0.973 | 0.744 | 0.789 | 0.900 | 1.59 | 2.62 | 66 | 366 | 0 | 5.407 | $1.0000 |
| 7 | `b005e871` | contextual(recursive)-512/50 | semantic | bm25 | 0.613 | 0.827 | 0.867 | 0.907 | 0.907 | 0.727 | 0.761 | 0.860 | 2.21 | 2.42 | 66 | 366 | 0 | 7.771 | $1.0000 |
| 8 | `ac8ac754` | recursive-512/50 | semantic | bm25 | 0.613 | 0.813 | 0.880 | 0.920 | 0.920 | 0.727 | 0.765 | 0.873 | 3.27 | 4.13 | 66 | 366 | 0 | 7.412 | $1.0000 |
| 9 | `e7272599` | contextual(recursive)-512/50 | hybrid(a=0.7) | none | 0.600 | 0.760 | 0.827 | 0.920 | 0.947 | 0.698 | 0.733 | 0.813 | 0.43 | 0.61 | 66 | 366 | 0 | 0.894 | $0.0000 |
| 10 | `78808a7c` | recursive-512/50 | hybrid(a=0.7) | none | 0.573 | 0.747 | 0.813 | 0.853 | 0.920 | 0.670 | 0.702 | 0.807 | 0.42 | 0.81 | 66 | 366 | 0 | 0.912 | $0.0000 |
| 11 | `4742151a` | contextual(recursive)-512/50 | semantic | none | 0.533 | 0.720 | 0.747 | 0.800 | 0.880 | 0.635 | 0.660 | 0.740 | 0.28 | 0.79 | 66 | 366 | 0 | 1.000 | $0.0000 |
| 12 | `5d16b8de` | recursive-512/50 | semantic | none | 0.493 | 0.680 | 0.720 | 0.773 | 0.853 | 0.601 | 0.628 | 0.713 | 0.28 | 0.74 | 66 | 366 | 0 | 1.000 | $0.0000 |

## Best per metric

- **hit@1**: 0.680 by `ca347b1b` (contextual(recursive)-512/50 · retrivex-hash-384 · keyword · none)
- **hit@3**: 0.880 by `ffc9dfea` (recursive-512/50 · retrivex-hash-384 · hybrid(a=0.7) · bm25)
- **hit@5**: 0.933 by `aa32e268` (contextual(recursive)-512/50 · retrivex-hash-384 · keyword · bm25)
- **hit@10**: 0.987 by `ca347b1b` (contextual(recursive)-512/50 · retrivex-hash-384 · keyword · none)
- **hit@20**: 1.000 by `ca347b1b` (contextual(recursive)-512/50 · retrivex-hash-384 · keyword · none)
- **mrr@10**: 0.787 by `ca347b1b` (contextual(recursive)-512/50 · retrivex-hash-384 · keyword · none)
- **ndcg@10**: 0.821 by `ca347b1b` (contextual(recursive)-512/50 · retrivex-hash-384 · keyword · none)
- **recall@5**: 0.920 by `aa32e268` (contextual(recursive)-512/50 · retrivex-hash-384 · keyword · bm25)
- **recall@20**: 1.000 by `ca347b1b` (contextual(recursive)-512/50 · retrivex-hash-384 · keyword · none)

## Pareto front: MRR@10 against estimated cost

| id | cell | MRR@10 | cost |
|---|---|---|---|
| `ca347b1b` | contextual(recursive)-512/50 · retrivex-hash-384 · keyword · none | 0.787 | $0.0000 |

## Best cell by group: `ca347b1b`

| group | items | hit@5 | MRR@10 |
|---|---|---|---|
| code | 15 | 0.800 | 0.628 |
| policy | 19 | 0.947 | 0.848 |
| support | 16 | 1.000 | 0.792 |
| technical | 25 | 0.920 | 0.835 |

## Contextual A/B

**3 of 6 arms cannot discriminate.** Each of those misses fewer than 5 of 75 questions at 20 without context (marked †), so one or two questions swing the relative figure widely. The index has 66 chunks and the top 20 is 30% of it. No significance test was run; no figure here establishes that contextual chunking helps or hurts.

75 answerable questions, 9 documents. Relative reduction is positive when contextual chunking fails less; recall@5 and MRR@10 are shown because they have more room to move than recall@20.

| retriever | reranker | failure@20 plain | failure@20 contextual | relative reduction | questions missed@20 plain → contextual | recall@5 plain → contextual | MRR@10 plain → contextual |
|---|---|---|---|---|---|---|---|
| semantic | none | 15.3% | 13.3% | +13% | 11.5 → 10.0 | 0.713 → 0.740 | 0.601 → 0.635 |
| semantic | bm25 | 8.0% | 9.3% | -17% | 6.0 → 7.0 | 0.873 → 0.860 | 0.727 → 0.727 |
| keyword | none † | 2.7% | 0.0% | +100% | 2.0 → 0.0 | 0.907 → 0.907 | 0.784 → 0.787 |
| keyword | bm25 † | 2.7% | 1.3% | +50% | 2.0 → 1.0 | 0.900 → 0.920 | 0.744 → 0.749 |
| hybrid(a=0.7) | none | 9.3% | 6.0% | +36% | 7.0 → 4.5 | 0.807 → 0.813 | 0.670 → 0.698 |
| hybrid(a=0.7) | bm25 † | 1.3% | 1.3% | +0% | 1.0 → 1.0 | 0.907 → 0.913 | 0.777 → 0.770 |

### Failure@20 by group (hybrid arms)

| group | questions | reranker | plain | contextual |
|---|---|---|---|---|
| code | 15 | none | 23.3% | 6.7% |
| policy | 19 | none | 5.3% | 10.5% |
| support | 16 | none | 9.4% | 3.1% |
| technical | 25 | none | 4.0% | 4.0% |
| code | 15 | bm25 | 6.7% | 6.7% |
| policy | 19 | bm25 | 0.0% | 0.0% |
| support | 16 | bm25 | 0.0% | 0.0% |
| technical | 25 | bm25 | 0.0% | 0.0% |

### Next to Anthropic's published reductions

| setup | Anthropic (failure@20 reduction) | this run |
|---|---|---|
| contextual embeddings + contextual BM25 | 49% (5.7% → 2.9%) | +36% (9.3% → 6.0%; 7.0 → 4.5 of 75 questions) |
| the same plus reranking | 67% (5.7% → 1.9%) | +0% (1.3% → 1.3%; 1.0 → 1.0 of 75 questions) |

This is context, not a replication ([source](https://www.anthropic.com/engineering/contextual-retrieval)). The offline context is deterministic (document title, heading path and the section's first sentence), not written by an LLM (chunk context sources: deterministic: 66). The embedder is a hash, not a semantic model. The reranker is BM25 and scores the chunk text **without** its context. It receives 40 candidates, not 150.
