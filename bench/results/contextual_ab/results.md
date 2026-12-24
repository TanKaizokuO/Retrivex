# Benchmark sweep: contextual_ab

- Cells: 12 (12 ok, 0 failed)
- Documents: 9 (21,663 extracted characters)
- Golden set: 80 items (75 answerable, 5 unanswerable; 80 curated, 0 synthetic). Labels are agent-curated (not human labels).
- Relevance: a chunk is relevant when it overlaps an evidence span by at least 50% of the span.
- Embeddings: retrivex-hash-384 (retrivex)
- LLM provider: fake (fake); LLM rerankers are only as good as it is.
- Seed 42, commit d6d0353, generated 2026-12-24T08:32:59+00:00.

Metrics average the answerable items only; an item no chunk of a cell can satisfy counts as 0 (column `unreach.`). `hit@2000c` and `MRR@2000c` read only the first 2,000 retrieved characters, so configurations with chunks of different sizes read the same amount of text. Unanswerable questions are scored apart: `unans. top-1` is the mean raw top-1 score (cosine for vector strategies, the keyword score for keyword search, the reranker's own score when reranked; scales differ, so compare within one only; n/a where the score is only a rank). Latency is retrieval plus reranking per query, without the query embedding. Cost is the estimated ingest cost plus 1,000 queries; rerankers are priced at a flat $0.001 per query (cost model of P15), so offline cells are not what a real run costs.

## Results sorted by MRR@10

| # | id | chunker | retriever | reranker | hit@1 | hit@3 | hit@5 | hit@10 | hit@20 | MRR@10 | nDCG@10 | R@5 | hit@2000c | MRR@2000c | p50 ms | p95 ms | chunks | avg chars | unreach. | unans. top-1 | cost |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `ca347b1b` | contextual(recursive)-512/50 | keyword | none | 0.693 | 0.867 | 0.920 | 0.987 | 1.000 | 0.795 | 0.826 | 0.913 | 0.920 | 0.784 | 0.27 | 0.63 | 66 | 366 | 0 | 6.344 | $0.0000 |
| 2 | `7c43a1d8` | contextual(recursive)-512/50 | hybrid(a=0.7) | bm25 | 0.680 | 0.867 | 0.947 | 0.987 | 1.000 | 0.790 | 0.820 | 0.933 | 0.947 | 0.784 | 18.53 | 26.50 | 66 | 366 | 0 | 4.729 | $1.0000 |
| 3 | `ffc259af` | recursive-512/50 | keyword | none | 0.680 | 0.853 | 0.920 | 0.973 | 0.973 | 0.784 | 0.813 | 0.907 | 0.920 | 0.776 | 0.27 | 0.50 | 66 | 366 | 0 | 8.303 | $0.0000 |
| 4 | `b005e871` | contextual(recursive)-512/50 | semantic | bm25 | 0.680 | 0.840 | 0.933 | 0.960 | 0.960 | 0.778 | 0.807 | 0.913 | 0.933 | 0.775 | 3.75 | 5.79 | 66 | 366 | 0 | 4.937 | $1.0000 |
| 5 | `ffc9dfea` | recursive-512/50 | hybrid(a=0.7) | bm25 | 0.653 | 0.880 | 0.920 | 0.987 | 0.987 | 0.777 | 0.810 | 0.907 | 0.933 | 0.769 | 2.53 | 4.37 | 66 | 366 | 0 | 7.325 | $1.0000 |
| 6 | `aa32e268` | contextual(recursive)-512/50 | keyword | bm25 | 0.627 | 0.867 | 0.947 | 0.973 | 1.000 | 0.759 | 0.803 | 0.933 | 0.947 | 0.756 | 2.06 | 3.44 | 66 | 366 | 0 | 4.412 | $1.0000 |
| 7 | `cb59d4ee` | recursive-512/50 | keyword | bm25 | 0.600 | 0.867 | 0.920 | 0.973 | 0.973 | 0.744 | 0.789 | 0.900 | 0.933 | 0.739 | 0.73 | 1.96 | 66 | 366 | 0 | 5.407 | $1.0000 |
| 8 | `e7272599` | contextual(recursive)-512/50 | hybrid(a=0.7) | none | 0.640 | 0.787 | 0.853 | 0.933 | 0.960 | 0.738 | 0.774 | 0.847 | 0.867 | 0.728 | 0.75 | 2.10 | 66 | 366 | 0 | 0.295 | $0.0000 |
| 9 | `ac8ac754` | recursive-512/50 | semantic | bm25 | 0.613 | 0.813 | 0.880 | 0.920 | 0.920 | 0.727 | 0.765 | 0.873 | 0.867 | 0.719 | 1.88 | 3.35 | 66 | 366 | 0 | 7.412 | $1.0000 |
| 10 | `78808a7c` | recursive-512/50 | hybrid(a=0.7) | none | 0.613 | 0.760 | 0.827 | 0.880 | 0.933 | 0.703 | 0.732 | 0.820 | 0.840 | 0.697 | 0.74 | 1.84 | 66 | 366 | 0 | 0.271 | $0.0000 |
| 11 | `4742151a` | contextual(recursive)-512/50 | semantic | none | 0.547 | 0.720 | 0.747 | 0.827 | 0.893 | 0.647 | 0.678 | 0.740 | 0.760 | 0.637 | 0.54 | 0.56 | 66 | 366 | 0 | 0.325 | $0.0000 |
| 12 | `5d16b8de` | recursive-512/50 | semantic | none | 0.493 | 0.680 | 0.720 | 0.773 | 0.853 | 0.601 | 0.628 | 0.713 | 0.720 | 0.594 | 0.54 | 0.56 | 66 | 366 | 0 | 0.287 | $0.0000 |

## Best per metric

- **hit@1**: 0.693 by `ca347b1b` (contextual(recursive)-512/50 · retrivex-hash-384 · keyword · none)
- **hit@3**: 0.880 by `ffc9dfea` (recursive-512/50 · retrivex-hash-384 · hybrid(a=0.7) · bm25)
- **hit@5**: 0.947 by `7c43a1d8` (contextual(recursive)-512/50 · retrivex-hash-384 · hybrid(a=0.7) · bm25)
- **hit@10**: 0.987 by `ca347b1b` (contextual(recursive)-512/50 · retrivex-hash-384 · keyword · none)
- **hit@20**: 1.000 by `ca347b1b` (contextual(recursive)-512/50 · retrivex-hash-384 · keyword · none)
- **mrr@10**: 0.795 by `ca347b1b` (contextual(recursive)-512/50 · retrivex-hash-384 · keyword · none)
- **ndcg@10**: 0.826 by `ca347b1b` (contextual(recursive)-512/50 · retrivex-hash-384 · keyword · none)
- **recall@5**: 0.933 by `7c43a1d8` (contextual(recursive)-512/50 · retrivex-hash-384 · hybrid(a=0.7) · bm25)
- **recall@20**: 1.000 by `ca347b1b` (contextual(recursive)-512/50 · retrivex-hash-384 · keyword · none)
- **hit@2000c**: 0.947 by `7c43a1d8` (contextual(recursive)-512/50 · retrivex-hash-384 · hybrid(a=0.7) · bm25)
- **mrr@2000c**: 0.784 by `ca347b1b` (contextual(recursive)-512/50 · retrivex-hash-384 · keyword · none)

## Pareto front: MRR@10 against estimated cost

| id | cell | MRR@10 | cost |
|---|---|---|---|
| `ca347b1b` | contextual(recursive)-512/50 · retrivex-hash-384 · keyword · none | 0.795 | $0.0000 |

## Best cell by group: `ca347b1b`

| group | items | hit@5 | MRR@10 | hit@2000c | MRR@2000c |
|---|---|---|---|---|---|
| code | 15 | 0.800 | 0.589 | 0.800 | 0.556 |
| policy | 19 | 0.947 | 0.847 | 0.947 | 0.839 |
| support | 16 | 0.938 | 0.771 | 0.938 | 0.760 |
| technical | 25 | 0.960 | 0.893 | 0.960 | 0.893 |

## Contextual A/B

**3 of 6 arms cannot discriminate.** Each of those misses fewer than 5 of 75 questions at 20 without context (marked †), so one or two questions swing the relative figure widely. The index has 66 chunks and the top 20 is 30% of it. No significance test was run; no figure here establishes that contextual chunking helps or hurts.

75 answerable questions, 9 documents. Relative reduction is positive when contextual chunking fails less; recall@5 and MRR@10 are shown because they have more room to move than recall@20.

| retriever | reranker | failure@20 plain | failure@20 contextual | relative reduction | questions missed@20 plain → contextual | recall@5 plain → contextual | MRR@10 plain → contextual |
|---|---|---|---|---|---|---|---|
| semantic | none | 15.3% | 12.0% | +22% | 11.5 → 9.0 | 0.713 → 0.740 | 0.601 → 0.647 |
| semantic | bm25 | 8.0% | 4.0% | +50% | 6.0 → 3.0 | 0.873 → 0.913 | 0.727 → 0.778 |
| keyword | none † | 2.7% | 0.0% | +100% | 2.0 → 0.0 | 0.907 → 0.913 | 0.784 → 0.795 |
| keyword | bm25 † | 2.7% | 0.0% | +100% | 2.0 → 0.0 | 0.900 → 0.933 | 0.744 → 0.759 |
| hybrid(a=0.7) | none | 7.3% | 4.7% | +36% | 5.5 → 3.5 | 0.820 → 0.847 | 0.703 → 0.738 |
| hybrid(a=0.7) | bm25 † | 1.3% | 0.0% | +100% | 1.0 → 0.0 | 0.907 → 0.933 | 0.777 → 0.790 |

### Failure@20 by group (hybrid arms)

| group | questions | reranker | plain | contextual |
|---|---|---|---|---|
| code | 15 | none | 30.0% | 6.7% |
| policy | 19 | none | 5.3% | 5.3% |
| support | 16 | none | 0.0% | 3.1% |
| technical | 25 | none | 0.0% | 4.0% |
| code | 15 | bm25 | 6.7% | 0.0% |
| policy | 19 | bm25 | 0.0% | 0.0% |
| support | 16 | bm25 | 0.0% | 0.0% |
| technical | 25 | bm25 | 0.0% | 0.0% |

### Next to Anthropic's published reductions

| setup | Anthropic (failure@20 reduction) | this run |
|---|---|---|
| contextual embeddings + contextual BM25 | 49% (5.7% → 2.9%) | +36% (7.3% → 4.7%; 5.5 → 3.5 of 75 questions) |
| the same plus reranking | 67% (5.7% → 1.9%) | +100% (1.3% → 0.0%; 1.0 → 0.0 of 75 questions) |

This is context, not a replication ([source](https://www.anthropic.com/engineering/contextual-retrieval)). The offline context is deterministic (document title, heading path and the section's first sentence), not written by an LLM (chunk context sources: deterministic: 66). The embedder is a hash, not a semantic model. The reranker is BM25 and scores the text the retriever indexed, context included. It receives 40 candidates, not 150.
