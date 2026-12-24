# Retrivex benchmark report

Generated from `bench/results/{default,calibration*,contextual_ab*,parity*}/results.json` by `retrivex bench calibrate`, `retrivex bench ab` and `retrivex bench parity`. Do not edit by hand.

## Result

**With `BAAI/bge-small-en-v1.5` embeddings and the evidence-based rules, the recommendation is the fixed default itself in 3 of 4 groups. The rules were chosen on these same numbers, so they do not show that the recommender beats the default.** Mean regret in MRR@10, lower is better: recommender 0.029, fixed default 0.044, random grid cell 0.104. Where it is the default it scores the same as the default, so the whole difference between the two comes from: code. With the corrected rules the recommender's was 0.115. It picks the best config in 1/4 groups (chance 0.12) and a top-3 config in 2/4 (chance 0.31). With 4 groups and no significance test, this describes these numbers and nothing wider. See the section on the R4 rules below.

With `retrivex-hash-384` the evidence-based rules give a mean regret of 0.109 (0.095 with the corrected rules: worse); a random cell's is 0.134 and the fixed default's 0.167.

Every calibration run over the headline grid (the grid without the stubbed LLM reranker: 48 cells per group), by MRR@10:

| embedder | rules | choice | best (ties count) | top-3 | mean regret | max regret |
|---|---|---|---|---|---|---|
| `BAAI/bge-small-en-v1.5` | evidence-based | Recommender, exactly as recommended | 1/4 | 2/4 | 0.029 | 0.056 |
| `BAAI/bge-small-en-v1.5` | evidence-based | Recommender, nearest grid cell | 0/4 | 1/4 | 0.044 | 0.059 |
| `BAAI/bge-small-en-v1.5` | evidence-based | Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 1/4 | 0.044 | 0.059 |
| `BAAI/bge-small-en-v1.5` | evidence-based | Random grid cell (expected) | 0.12/4 | 0.33/4 | 0.104 | n/a |
| `BAAI/bge-small-en-v1.5` | corrected | Recommender, exactly as recommended | 0/4 | 0/4 | 0.115 | 0.149 |
| `BAAI/bge-small-en-v1.5` | corrected | Recommender, nearest grid cell | 0/4 | 0/4 | 0.128 | 0.165 |
| `BAAI/bge-small-en-v1.5` | corrected | Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 1/4 | 0.044 | 0.059 |
| `BAAI/bge-small-en-v1.5` | corrected | Random grid cell (expected) | 0.12/4 | 0.33/4 | 0.104 | n/a |
| `retrivex-hash-384` | evidence-based | Recommender, exactly as recommended | 0/4 | 0/4 | 0.109 | 0.165 |
| `retrivex-hash-384` | evidence-based | Recommender, nearest grid cell | 0/4 | 0/4 | 0.115 | 0.165 |
| `retrivex-hash-384` | evidence-based | Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 0/4 | 0.167 | 0.185 |
| `retrivex-hash-384` | evidence-based | Random grid cell (expected) | 0.12/4 | 0.29/4 | 0.134 | n/a |
| `retrivex-hash-384` | corrected | Recommender, exactly as recommended | 0/4 | 0/4 | 0.095 | 0.120 |
| `retrivex-hash-384` | corrected | Recommender, nearest grid cell | 0/4 | 0/4 | 0.108 | 0.165 |
| `retrivex-hash-384` | corrected | Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 0/4 | 0.167 | 0.185 |
| `retrivex-hash-384` | corrected | Random grid cell (expected) | 0.12/4 | 0.29/4 | 0.134 | n/a |

The same by MRR within 2,000 retrieved characters, which does not reward larger chunks:

| embedder | rules | choice | best (ties count) | top-3 | mean regret | max regret |
|---|---|---|---|---|---|---|
| `BAAI/bge-small-en-v1.5` | evidence-based | Recommender, exactly as recommended | 1/4 | 2/4 | 0.030 | 0.062 |
| `BAAI/bge-small-en-v1.5` | evidence-based | Recommender, nearest grid cell | 0/4 | 1/4 | 0.043 | 0.062 |
| `BAAI/bge-small-en-v1.5` | evidence-based | Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 1/4 | 0.043 | 0.062 |
| `BAAI/bge-small-en-v1.5` | evidence-based | Random grid cell (expected) | 0.12/4 | 0.31/4 | 0.108 | n/a |
| `BAAI/bge-small-en-v1.5` | corrected | Recommender, exactly as recommended | 0/4 | 0/4 | 0.112 | 0.158 |
| `BAAI/bge-small-en-v1.5` | corrected | Recommender, nearest grid cell | 0/4 | 0/4 | 0.126 | 0.165 |
| `BAAI/bge-small-en-v1.5` | corrected | Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 1/4 | 0.043 | 0.062 |
| `BAAI/bge-small-en-v1.5` | corrected | Random grid cell (expected) | 0.12/4 | 0.31/4 | 0.108 | n/a |
| `retrivex-hash-384` | evidence-based | Recommender, exactly as recommended | 0/4 | 0/4 | 0.111 | 0.165 |
| `retrivex-hash-384` | evidence-based | Recommender, nearest grid cell | 0/4 | 0/4 | 0.120 | 0.165 |
| `retrivex-hash-384` | evidence-based | Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 0/4 | 0.178 | 0.203 |
| `retrivex-hash-384` | evidence-based | Random grid cell (expected) | 0.12/4 | 0.29/4 | 0.148 | n/a |
| `retrivex-hash-384` | corrected | Recommender, exactly as recommended | 0/4 | 0/4 | 0.097 | 0.120 |
| `retrivex-hash-384` | corrected | Recommender, nearest grid cell | 0/4 | 0/4 | 0.110 | 0.165 |
| `retrivex-hash-384` | corrected | Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 0/4 | 0.178 | 0.203 |
| `retrivex-hash-384` | corrected | Random grid cell (expected) | 0.12/4 | 0.29/4 | 0.148 | n/a |

## What explained the recommender's result before R4: its reranker

With no cross-encoder available the corrected rules (revision 2) recommended a BM25 rerank whatever the embedder. It re-orders the retrieved candidates by words alone, which discards the ranking the embedder produced. This is a diagnostic from the same in-sample cells of the revision 2 runs, not a tested improvement. R4 (revision 3) acted on it: with a real embedder no reranker is recommended now; the hash embedder keeps the BM25 rerank.

### `BAAI/bge-small-en-v1.5`

| retriever | MRR@10 without a reranker | with BM25 rerank | change | cell pairs worse |
|---|---|---|---|---|
| semantic | 0.857 | 0.811 | -0.046 | 17/24 |
| keyword | 0.840 | 0.794 | -0.046 | 17/24 |
| hybrid(a=0.7) | 0.885 | 0.811 | -0.075 | 19/24 |
| mmr(lambda=0.5) | 0.831 | 0.812 | -0.019 | 15/24 |

Nearest grid cell of each recommendation that reranks with BM25 (4 of 4 groups): mean regret 0.128 as recommended, 0.040 for the same cell without the reranker (fixed default: 0.044).

### `retrivex-hash-384`

| retriever | MRR@10 without a reranker | with BM25 rerank | change | cell pairs worse |
|---|---|---|---|---|
| semantic | 0.707 | 0.809 | +0.102 | 1/24 |
| keyword | 0.840 | 0.794 | -0.046 | 18/24 |
| hybrid(a=0.7) | 0.789 | 0.809 | +0.020 | 7/24 |
| mmr(lambda=0.5) | 0.680 | 0.809 | +0.129 | 0/24 |

Nearest grid cell of each recommendation that reranks with BM25 (4 of 4 groups): mean regret 0.108 as recommended, 0.125 for the same cell without the reranker (fixed default: 0.167).

## What was wrong with the earlier numbers

A review of the code behind the previously published results (commit 8206876) found these faults. All were fixed and every result was regenerated after that review, with the recommender rules, golden set, corpus and grid unchanged.

- **The benchmark did not describe the product's keyword search.** Postgres required every word of the question (`websearch_to_tsquery`); the in-memory BM25 of the benchmark accepts any. Measured before the fix, on the 75 answerable questions (chunks of 512/50): keyword MRR@10 0.260 on Postgres against 0.784 in memory, with no result at all for 52 questions; hybrid 0.615 against 0.671 (hash) and 0.842 against 0.869 (bge). The product now matches any term; the current figures are below.
- **MMR with a reranker was plain semantic search.** MMR chose 20 of 20 candidates. It now chooses from the same number of candidates in every cell of a sweep (40 here), where the index has them.
- **A fixed k favours large chunks**, which read more text. Hit rate and MRR within 2,000 retrieved characters are now shown beside the MRR@10 figures.
- **The unanswerable top-1 score was 1.0 by construction** (min-max scaling). It is now the raw score, and left out where the score is only a rank.
- **nDCG's ideal ignored parent and sentence windows**, which could score a hit as 0.
- **Rerankers did not see the context** of contextual chunks, though retrieval did.
- Two reply parsers misread a count in a sentence and a verdict in bold.

Most of these do not touch the cells the recommender was then measured with (hybrid with a BM25 rerank over plain chunks, searched in memory), so its own figures were not expected to move; the random-cell baseline can move through the MMR cells.

Headline figures published before these fixes (mean regret in MRR@10, lower is better):

| embedder | recommender | random cell | fixed default |
|---|---|---|---|
| `BAAI/bge-small-en-v1.5` | 0.115 | 0.104 | 0.044 |
| `retrivex-hash-384` | 0.095 | 0.134 | 0.162 |

The "corrected" rules are those of P22b: the short-document modifier no longer shrinks a `code_aware` chunk. That correction was prompted by a result for the code group on this same corpus, so it is not independently tested. Results from before it are in git history and `docs/build-log.md`.

### Second review

A second review (of commit eddb257) found that the candidate pool depended on the number of results asked for. In the default sweep each search leg fetched 20 candidates without a reranker and 40 with one, and the product fetched 10. The hybrid score is a min-max over that pool, so the measured effect of a reranker included a pool effect, and the product's top 5 differed from the benchmark's first 5 in 29 of 75 questions (hybrid, hash embedder, recursive 512/50). Both now use one rule: each leg of semantic, keyword, hybrid and metadata-filter search fetches `max(40, fetch_k, 2 * top_k)` candidates, and every cell of a sweep gets the same breadth (40 in the default grid, 80 in the A/B). The rule was chosen for that consistency, not for the score.

The same review found that the unanswerable top-1 figure (`unans. top-1` in the sweep tables) was the best score anywhere in the list, not the first result's. It now reads the first result; no other metric uses it.

A failed query, a question that does not fit the corpus and a group missing from a mean are now errors or are named. None had occurred in the published runs.

A later correction also moved the contextual-chunk figures (A/B): a chunk whose overlap began before a heading was labelled, in the context that is embedded and indexed, with the section before the heading (26 of the 66 chunks). The "after" values of the contextual rows include both corrections; plain chunks are not affected.

Before (commit eddb257) and after, with the same rules (the corrected ones, revision 2), corpus, questions and grid. Regret and failure@20: lower is better. MRR@10: higher is better.

| embedder | figure | before | after |
|---|---|---|---|
| `BAAI/bge-small-en-v1.5` | Mean regret: recommender, exactly as recommended | 0.115 | 0.115 |
| `BAAI/bge-small-en-v1.5` | Mean regret: recommender, nearest grid cell | 0.128 | 0.128 |
| `BAAI/bge-small-en-v1.5` | Mean regret: random grid cell | 0.104 | 0.104 |
| `BAAI/bge-small-en-v1.5` | Mean regret: fixed default | 0.044 | 0.044 |
| `BAAI/bge-small-en-v1.5` | Hybrid without a reranker, MRR@10: per-group indexes | 0.884 | 0.885 |
| `BAAI/bge-small-en-v1.5` | Hybrid without a reranker, MRR@10: A/B, plain chunks | 0.876 | 0.868 |
| `BAAI/bge-small-en-v1.5` | Hybrid without a reranker, MRR@10: A/B, contextual chunks | 0.797 | 0.853 |
| `BAAI/bge-small-en-v1.5` | Hybrid without a reranker, failure@20: A/B, plain chunks | 1.3% | 1.3% |
| `BAAI/bge-small-en-v1.5` | Hybrid without a reranker, failure@20: A/B, contextual chunks | 0.0% | 0.0% |
| `retrivex-hash-384` | Mean regret: recommender, exactly as recommended | 0.095 | 0.095 |
| `retrivex-hash-384` | Mean regret: recommender, nearest grid cell | 0.108 | 0.108 |
| `retrivex-hash-384` | Mean regret: random grid cell | 0.134 | 0.134 |
| `retrivex-hash-384` | Mean regret: fixed default | 0.162 | 0.167 |
| `retrivex-hash-384` | Hybrid without a reranker, MRR@10: per-group indexes | 0.788 | 0.789 |
| `retrivex-hash-384` | Hybrid without a reranker, MRR@10: whole corpus, mean of the chunkers | 0.654 | 0.673 |
| `retrivex-hash-384` | Hybrid without a reranker, MRR@10: A/B, plain chunks | 0.670 | 0.703 |
| `retrivex-hash-384` | Hybrid without a reranker, MRR@10: A/B, contextual chunks | 0.698 | 0.738 |
| `retrivex-hash-384` | Hybrid without a reranker, failure@20: A/B, plain chunks | 9.3% | 7.3% |
| `retrivex-hash-384` | Hybrid without a reranker, failure@20: A/B, contextual chunks | 6.0% | 4.7% |

## Benchmark against the product: keyword and hybrid search

The benchmark searches in memory (BM25, which weighs rare terms up); the product searches Postgres (`ts_rank_cd`, which does not). Both match any term. The same 75 answerable questions over the same 66 chunks (recursive 512/50, top 10, alpha 0.7):

| embedder | strategy | MRR@10 memory | MRR@10 Postgres | recall@10 memory | recall@10 Postgres |
|---|---|---|---|---|---|
| `BAAI/bge-small-en-v1.5` | keyword | 0.784 | 0.769 | 0.973 | 0.987 |
| `BAAI/bge-small-en-v1.5` | hybrid | 0.876 | 0.866 | 0.987 | 0.987 |
| `retrivex-hash-384` | keyword | 0.784 | 0.769 | 0.973 | 0.987 |
| `retrivex-hash-384` | hybrid | 0.670 | 0.683 | 0.853 | 0.847 |

Keyword search does not use the embedder. The largest MRR@10 difference (memory minus Postgres) is +0.014. Every other figure in this report is from the in-memory backend, so read it with that difference in mind. This compares one chunking configuration without a reranker.

## Read this first

- **Real embedder** (`BAAI/bge-small-en-v1.5`): a small local model, run on a CPU, with the query instruction of its model card. One model; others may rank cells differently.
- **Hash embedder** (`retrivex-hash-384`): token hashing, not a semantic model. It favours lexical overlap, so its numbers say little about real embedding models.
- **Fake LLM**: an offline stub stands in wherever a language model would run. No real LLM was called, so cells reranked by `llm_pointwise` are left out of the headline.
- **No cross-encoder** was run in these calibrations, and the recommender was told none is available. After a real embedder it now recommends no reranker either way. After the hash embedder it recommends `flashrank` (BM25) here, and a cross-encoder where the `local` extra is installed, which these runs do not measure.
- **Labels are agent-curated**, not human: the corpus and the golden questions were written by coding agents for this project, with verbatim evidence quotes.
- **Small corpus and groups**: code 15 questions / 2 documents / 4,005 characters, policy 19 questions / 2 documents / 5,186 characters, support 16 questions / 3 documents / 5,067 characters, technical 25 questions / 2 documents / 7,405 characters. One question moves a group's MRR by several hundredths, and many cells tie. Rank is 1 + the number of cells with a strictly higher MRR@10, so tied cells share the better rank.
- **In-sample**: the rules and these results share one corpus, and the `measured` block the recommend API attaches comes from it. This is not independent validation.
- **The evidence-based rules were chosen on these numbers**: how they score here was known before they were written.
- Corpus: corpus, questions: acme.jsonl.
- **Held-out test**: the rules were also run once on documents nobody tuned on: [heldout-report.md](heldout-report.md).

## Chunk sizes, at fixed k and at equal characters

Means over the retrievers and rerankers of the grid, stubbed reranker left out. `hit@2000c` and `MRR@2000c` count only the first 2,000 retrieved characters; the chunk that crosses the limit is cut there. Rankings hold at most 10 results, so a chunker with very small chunks can read less than the budget.

### Whole corpus, `retrivex-hash-384` (75 questions, 21,663 characters)

| chunker | hit@5 | MRR@10 | hit@2000c | MRR@2000c |
|---|---|---|---|---|
| fixed-512/50 | 0.820 | 0.694 | 0.798 | 0.683 |
| recursive-512/50 | 0.813 | 0.679 | 0.818 | 0.675 |
| recursive-1024/100 | 0.865 | 0.725 | 0.770 | 0.692 |
| sentence-512 | 0.828 | 0.657 | 0.822 | 0.650 |
| heading_based-1024 | 0.822 | 0.691 | 0.797 | 0.680 |
| semantic-512 | 0.808 | 0.676 | 0.817 | 0.670 |

### Per-group indexes, `BAAI/bge-small-en-v1.5` (weighted by questions)

| chunker | hit@5 | MRR@10 | hit@2000c | MRR@2000c |
|---|---|---|---|---|
| fixed-512/50 | 0.950 | 0.822 | 0.948 | 0.816 |
| recursive-512/50 | 0.968 | 0.829 | 0.968 | 0.825 |
| recursive-1024/100 | 0.997 | 0.863 | 0.942 | 0.846 |
| sentence-512 | 0.972 | 0.799 | 0.977 | 0.797 |
| heading_based-1024 | 0.992 | 0.840 | 0.955 | 0.828 |
| semantic-512 | 0.965 | 0.827 | 0.968 | 0.824 |

### Per-group indexes, `retrivex-hash-384` (weighted by questions)

| chunker | hit@5 | MRR@10 | hit@2000c | MRR@2000c |
|---|---|---|---|---|
| fixed-512/50 | 0.927 | 0.767 | 0.920 | 0.757 |
| recursive-512/50 | 0.932 | 0.768 | 0.938 | 0.761 |
| recursive-1024/100 | 0.982 | 0.828 | 0.898 | 0.801 |
| sentence-512 | 0.937 | 0.748 | 0.940 | 0.742 |
| heading_based-1024 | 0.975 | 0.798 | 0.912 | 0.779 |
| semantic-512 | 0.942 | 0.770 | 0.950 | 0.765 |

## Where MMR could not differ from semantic search

MMR differs only if the index holds more chunks than it returns: 20 to a reranker, 10 without one. Chunks per group (`BAAI/bge-small-en-v1.5`; ‡: at most 20, so a reranker gets every chunk from either strategy and those cells do not test MMR, apart from how ties break):

| chunker | code | policy | support | technical |
|---|---|---|---|---|
| fixed-512/50 | 9 ‡ | 12 ‡ | 12 ‡ | 17 ‡ |
| recursive-512/50 | 13 ‡ | 15 ‡ | 15 ‡ | 23 |
| recursive-1024/100 | 6 ‡ | 7 ‡ | 7 ‡ | 10 ‡ |
| sentence-512 | 13 ‡ | 13 ‡ | 13 ‡ | 18 ‡ |
| heading_based-1024 | 6 ‡ | 11 ‡ | 18 ‡ | 32 |
| semantic-512 | 11 ‡ | 15 ‡ | 17 ‡ | 20 ‡ |

22 of 24 group indexes are that small. Without a reranker the order still matters, so MMR can score differently; where an index has at most 10 chunks it returns the same set as semantic search.

MMR here chooses from 40 candidates. The product's MMR chooses from the larger of `fetch_k` (20 by default) and twice the number of chunks asked for, so at its defaults without a reranker it chooses from fewer than these cells do.

## Recommender calibration

For each group: analyse its documents as a project would be, take the rule engine's recommendation (priority accuracy, budget moderate), run the whole sweep grid on those documents and that group's questions, and see where the recommendation lands, both as the nearest grid cell and run exactly as recommended.

### By group: `BAAI/bge-small-en-v1.5`, evidence-based rules

Commit 41bec8c, 2026-12-23T21:56:37+00:00.

| group | recommended (chunking, retriever, reranker) | exact: MRR@10 (rank) | nearest cell: MRR@10 (rank) | fixed default: MRR@10 (rank) | best MRR@10 | cells at best |
|---|---|---|---|---|---|---|
| code | code_aware 400/0, hybrid, none | 0.750 (1/49) | 0.682 (10/48) | 0.682 (10/48) | 0.741 | 1 |
| policy | recursive 512/50, hybrid, none | 0.961 (8/48) | 0.961 (8/48) | 0.961 (8/48) | 1.000 | 1 |
| support | recursive 512/50, hybrid, none | 0.882 (19/48) | 0.882 (19/48) | 0.882 (19/48) | 0.938 | 3 |
| technical | recursive 512/50, hybrid, none | 0.980 (2/48) | 0.980 (2/48) | 0.980 (2/48) | 1.000 | 1 |

The same choices by MRR within 2,000 retrieved characters (the recommended and default chunk sizes differ, so compare these as well):

| group | exact: MRR@2000c (rank) | nearest cell (rank) | fixed default (rank) | best MRR@2000c | cells at best |
|---|---|---|---|---|---|
| code | 0.750 (1/49) | 0.672 (7/48) | 0.672 (7/48) | 0.722 | 1 |
| policy | 0.961 (8/48) | 0.961 (8/48) | 0.961 (8/48) | 1.000 | 1 |
| support | 0.875 (17/48) | 0.875 (17/48) | 0.875 (17/48) | 0.938 | 3 |
| technical | 0.980 (2/48) | 0.980 (2/48) | 0.980 (2/48) | 1.000 | 1 |

### By group: `retrivex-hash-384`, evidence-based rules

Commit 41bec8c, 2026-12-23T21:56:19+00:00.

| group | recommended (chunking, retriever, reranker) | exact: MRR@10 (rank) | nearest cell: MRR@10 (rank) | fixed default: MRR@10 (rank) | best MRR@10 | cells at best |
|---|---|---|---|---|---|---|
| code | code_aware 400/0, hybrid, flashrank | 0.663 (6/49) | 0.639 (8/48) | 0.558 (36/48) | 0.739 | 1 |
| policy | recursive 512/50, hybrid, flashrank | 0.860 (24/49) | 0.860 (24/48) | 0.763 (37/48) | 0.947 | 1 |
| support | recursive 512/50, hybrid, flashrank | 0.773 (36/49) | 0.773 (36/48) | 0.753 (41/48) | 0.938 | 3 |
| technical | recursive 512/50, hybrid, flashrank | 0.870 (16/49) | 0.870 (16/48) | 0.860 (18/48) | 0.980 | 1 |

The same choices by MRR within 2,000 retrieved characters (the recommended and default chunk sizes differ, so compare these as well):

| group | exact: MRR@2000c (rank) | nearest cell (rank) | fixed default (rank) | best MRR@2000c | cells at best |
|---|---|---|---|---|---|
| code | 0.663 (4/49) | 0.628 (8/48) | 0.541 (29/48) | 0.739 | 1 |
| policy | 0.853 (25/49) | 0.853 (25/48) | 0.754 (36/48) | 0.947 | 1 |
| support | 0.773 (33/49) | 0.773 (33/48) | 0.734 (40/48) | 0.938 | 3 |
| technical | 0.870 (16/49) | 0.870 (16/48) | 0.860 (18/48) | 0.980 | 1 |

## R4 rules: before and after

R4 starts from the fixed default (recursive 512/50, hybrid, no reranker) and leaves it only where the benchmark supported that: code_aware 400/0 for code-heavy content, and a reranker only after the offline hash embedder. The reasoning is in `docs/build-log.md` (R4), written before the rules changed. **The rules were chosen on these same numbers**, so "after" is not a test of them and says nothing about another corpus.

Mean regret in MRR@10, recommendation run exactly as recommended (lower is better):

| embedder | rules | recommender | random cell | fixed default |
|---|---|---|---|---|
| `BAAI/bge-small-en-v1.5` | corrected | 0.115 | 0.104 | 0.044 |
| `BAAI/bge-small-en-v1.5` | evidence-based | 0.029 | 0.104 | 0.044 |
| `retrivex-hash-384` | corrected | 0.095 | 0.134 | 0.167 |
| `retrivex-hash-384` | evidence-based | 0.109 | 0.134 | 0.167 |

- `BAAI/bge-small-en-v1.5`: the result is better, 0.115 to 0.029. The recommendation is now the fixed default itself in 3 of 4 groups (not in: code). Against one best per group for every choice: recommender 0.029, fixed default 0.046, random cell 0.106.
- `retrivex-hash-384`: the result is worse, 0.095 to 0.109. The recommendation is now the fixed default itself in 0 of 4 groups (not in: code, policy, support, technical). It keeps a reranker in every group, which the fixed default does not have. Against one best per group for every choice: recommender 0.109, fixed default 0.167, random cell 0.134.

The headline counts a recommended cell that is outside the grid in the best for the recommender only, so it can show the fixed default closer than it is; the figures against one best per group do not.

| embedder | group | recommended before | recommended after | before: MRR@10 (rank) | after: MRR@10 (rank) |
|---|---|---|---|---|---|
| `BAAI/bge-small-en-v1.5` | code | code_aware 400/0, hybrid, flashrank | code_aware 400/0, hybrid, none | 0.663 (13/49) | 0.750 (1/49) |
| `BAAI/bge-small-en-v1.5` | policy | heading_based 512/50, hybrid, flashrank | recursive 512/50, hybrid, none | 0.851 (42/49) | 0.961 (8/48) |
| `BAAI/bge-small-en-v1.5` | support | paragraph 400/50, hybrid, flashrank | recursive 512/50, hybrid, none | 0.818 (34/49) | 0.882 (19/48) |
| `BAAI/bge-small-en-v1.5` | technical | heading_based 600/75, hybrid, flashrank | recursive 512/50, hybrid, none | 0.888 (23/49) | 0.980 (2/48) |
| `retrivex-hash-384` | code | code_aware 400/0, hybrid, flashrank | unchanged | 0.663 (6/49) | 0.663 (6/49) |
| `retrivex-hash-384` | policy | heading_based 512/50, hybrid, flashrank | recursive 512/50, hybrid, flashrank | 0.851 (28/49) | 0.860 (24/49) |
| `retrivex-hash-384` | support | paragraph 400/50, hybrid, flashrank | recursive 512/50, hybrid, flashrank | 0.818 (23/49) | 0.773 (36/49) |
| `retrivex-hash-384` | technical | heading_based 600/75, hybrid, flashrank | recursive 512/50, hybrid, flashrank | 0.893 (6/49) | 0.870 (16/49) |

## Secondary: the full grid, stubbed reranker included

The `llm_pointwise` cells score with a stub, not a model. They are shown so the headline's exclusion can be checked.

### Full grid: `BAAI/bge-small-en-v1.5`, evidence-based rules

**The recommender picked the best config in 0/4 groups and a top-3 config in 1/4. Mean regret: 0.062 MRR@10 (largest 0.102).** These figures use the grid cell nearest to each recommendation; 1 of 4 recommendations had no exact cell in the grid. Run exactly as recommended, it is best in 0/4 and top-3 in 1/4, with mean regret 0.045. **Against a cell drawn at random from the grid (mean regret 0.103), the nearest cell is better than chance (0.062) and the exact recommendation is better than chance (0.045).** Each group has its own grid of 72 cells.

Rank is 1 + the number of cells with a strictly higher MRR@10, so tied cells share a rank; "best, untied" counts only groups where no other cell matches the recommended one.

| choice | best (ties count) | best, untied | top-3 | mean regret | max regret |
|---|---|---|---|---|---|
| Recommender, nearest grid cell | 0/4 | 0/4 | 1/4 | 0.062 | 0.102 |
| Recommender, exactly as recommended | 0/4 | 0/4 | 1/4 | 0.045 | 0.087 |
| Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 0/4 | 1/4 | 0.062 | 0.102 |
| Recommender, whole-corpus index | 1/4 | 1/4 | 2/4 | 0.030 | 0.083 |

Chance baseline: a cell drawn at random from the grid would be expected to be best in 0.12 of 4 groups and top-3 in 0.35, with mean regret 0.103. The whole-corpus row searches the same questions against all documents (a sensitivity check, not the headline).

### By group

| group | questions | recommended (chunking, retriever, reranker) | measured cell | exact | MRR@10 | best MRR@10 | regret | rank | tied with it | cells at best |
|---|---|---|---|---|---|---|---|---|---|---|
| code | 15 | code_aware 400/0, hybrid, none | recursive-512/50, hybrid(a=0.7), none | no | 0.682 | 0.783 | 0.102 | 30/72 | 0 | 1 |
| policy | 19 | recursive 512/50, hybrid, none | recursive-512/50, hybrid(a=0.7), none | yes | 0.961 | 1.000 | 0.039 | 14/72 | 8 | 1 |
| support | 16 | recursive 512/50, hybrid, none | recursive-512/50, hybrid(a=0.7), none | yes | 0.882 | 0.969 | 0.087 | 34/72 | 0 | 6 |
| technical | 25 | recursive 512/50, hybrid, none | recursive-512/50, hybrid(a=0.7), none | yes | 0.980 | 1.000 | 0.020 | 2/72 | 3 | 1 |

### The recommendation run exactly as recommended

Ranked among the grid cells plus itself. (`measured` in the recommend API ranks it without the stubbed cells, as the headline does.)

| group | configuration | MRR@10 | best MRR@10 | regret | rank |
|---|---|---|---|---|---|
| code | code_aware-400, hybrid(a=0.7), none | 0.750 | 0.783 | 0.033 | 8/73 |
| policy | recursive-512/50, hybrid(a=0.7), none | 0.961 | 1.000 | 0.039 | 14/72 |
| support | recursive-512/50, hybrid(a=0.7), none | 0.882 | 0.969 | 0.087 | 34/72 |
| technical | recursive-512/50, hybrid(a=0.7), none | 0.980 | 1.000 | 0.020 | 2/72 |

### Best cells by group (up to three of the tied ones)

- **code** (1 at best): semantic-512, keyword, llm_pointwise
- **policy** (1 at best): recursive-1024/100, hybrid(a=0.7), none
- **support** (6 at best): fixed-512/50, hybrid(a=0.7), llm_pointwise; recursive-1024/100, mmr(lambda=0.5), llm_pointwise; fixed-512/50, semantic, llm_pointwise
- **technical** (1 at best): recursive-1024/100, hybrid(a=0.7), none

### Where the grid could not measure the recommendation exactly

- **code**, chunking: recommended `code_aware 400/0`, measured `recursive 512/50`

Recommended augmentations are not part of the grid, so none of them was measured:

- **code**: reranking: lost_in_middle
- **policy**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity
- **support**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity
- **technical**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity

### Full grid: `retrivex-hash-384`, evidence-based rules

**The recommender picked the best config in 0/4 groups and a top-3 config in 0/4. Mean regret: 0.136 MRR@10 (largest 0.196).** These figures use the grid cell nearest to each recommendation; 1 of 4 recommendations had no exact cell in the grid. Run exactly as recommended, it is best in 0/4 and top-3 in 0/4, with mean regret 0.130. **Against a cell drawn at random from the grid (mean regret 0.130), the nearest cell is no different from chance (0.136) and the exact recommendation is no different from chance (0.130).** Each group has its own grid of 72 cells.

Rank is 1 + the number of cells with a strictly higher MRR@10, so tied cells share a rank; "best, untied" counts only groups where no other cell matches the recommended one.

| choice | best (ties count) | best, untied | top-3 | mean regret | max regret |
|---|---|---|---|---|---|
| Recommender, nearest grid cell | 0/4 | 0/4 | 0/4 | 0.136 | 0.196 |
| Recommender, exactly as recommended | 0/4 | 0/4 | 0/4 | 0.130 | 0.196 |
| Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 0/4 | 0/4 | 0.188 | 0.231 |
| Recommender, whole-corpus index | 0/4 | 0/4 | 0/4 | 0.134 | 0.170 |

Chance baseline: a cell drawn at random from the grid would be expected to be best in 0.14 of 4 groups and top-3 in 0.31, with mean regret 0.130. The whole-corpus row searches the same questions against all documents (a sensitivity check, not the headline).

### By group

| group | questions | recommended (chunking, retriever, reranker) | measured cell | exact | MRR@10 | best MRR@10 | regret | rank | tied with it | cells at best |
|---|---|---|---|---|---|---|---|---|---|---|
| code | 15 | code_aware 400/0, hybrid, flashrank | recursive-512/50, hybrid(a=0.7), bm25 | no | 0.639 | 0.789 | 0.150 | 31/72 | 9 | 1 |
| policy | 19 | recursive 512/50, hybrid, flashrank | recursive-512/50, hybrid(a=0.7), bm25 | yes | 0.860 | 0.947 | 0.087 | 48/72 | 2 | 6 |
| support | 16 | recursive 512/50, hybrid, flashrank | recursive-512/50, hybrid(a=0.7), bm25 | yes | 0.773 | 0.969 | 0.196 | 60/72 | 2 | 1 |
| technical | 25 | recursive 512/50, hybrid, flashrank | recursive-512/50, hybrid(a=0.7), bm25 | yes | 0.870 | 0.980 | 0.110 | 29/72 | 0 | 2 |

### The recommendation run exactly as recommended

Ranked among the grid cells plus itself. (`measured` in the recommend API ranks it without the stubbed cells, as the headline does.)

| group | configuration | MRR@10 | best MRR@10 | regret | rank |
|---|---|---|---|---|---|
| code | code_aware-400, hybrid(a=0.7), flashrank | 0.663 | 0.789 | 0.126 | 22/73 |
| policy | recursive-512/50, hybrid(a=0.7), flashrank | 0.860 | 0.947 | 0.087 | 48/73 |
| support | recursive-512/50, hybrid(a=0.7), flashrank | 0.773 | 0.969 | 0.196 | 60/73 |
| technical | recursive-512/50, hybrid(a=0.7), flashrank | 0.870 | 0.980 | 0.110 | 29/73 |

### Best cells by group (up to three of the tied ones)

- **code** (1 at best): semantic-512, keyword, llm_pointwise
- **policy** (6 at best): recursive-1024/100, hybrid(a=0.7), llm_pointwise; recursive-1024/100, keyword, llm_pointwise; recursive-1024/100, mmr(lambda=0.5), llm_pointwise
- **support** (1 at best): semantic-512, keyword, llm_pointwise
- **technical** (2 at best): recursive-1024/100, keyword, none; recursive-1024/100, keyword, llm_pointwise

### Where the grid could not measure the recommendation exactly

- **code**, chunking: recommended `code_aware 400/0`, measured `recursive 512/50`

Recommended augmentations are not part of the grid, so none of them was measured:

- **code**: reranking: lost_in_middle
- **policy**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity
- **support**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity
- **technical**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity

## Contextual chunking A/B

Recursive 512/50 against the same chunks with a context prefix, over the whole corpus.

### A/B with `BAAI/bge-small-en-v1.5`

Commit d6d0353, 2026-12-24T08:33:16+00:00.

**This A/B cannot discriminate.** Every baseline arm misses fewer than 5 of 75 questions at 20 without context (marked †), so one or two questions swing the relative figure widely. The index has 66 chunks and the top 20 is 30% of it. No significance test was run; no figure here establishes that contextual chunking helps or hurts.

75 answerable questions, 9 documents. Relative reduction is positive when contextual chunking fails less; recall@5 and MRR@10 are shown because they have more room to move than recall@20.

| retriever | reranker | failure@20 plain | failure@20 contextual | relative reduction | questions missed@20 plain → contextual | recall@5 plain → contextual | MRR@10 plain → contextual |
|---|---|---|---|---|---|---|---|
| semantic | none † | 1.3% | 0.0% | +100% | 1.0 → 0.0 | 0.933 → 0.907 | 0.827 → 0.785 |
| semantic | bm25 † | 1.3% | 0.0% | +100% | 1.0 → 0.0 | 0.907 → 0.967 | 0.743 → 0.770 |
| keyword | none † | 2.7% | 0.0% | +100% | 2.0 → 0.0 | 0.907 → 0.913 | 0.784 → 0.795 |
| keyword | bm25 † | 2.7% | 0.0% | +100% | 2.0 → 0.0 | 0.900 → 0.933 | 0.744 → 0.759 |
| hybrid(a=0.7) | none † | 1.3% | 0.0% | +100% | 1.0 → 0.0 | 0.973 → 0.967 | 0.868 → 0.853 |
| hybrid(a=0.7) | bm25 † | 1.3% | 0.0% | +100% | 1.0 → 0.0 | 0.907 → 0.947 | 0.762 → 0.759 |

#### Failure@20 by group (hybrid arms)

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

#### Next to Anthropic's published reductions

| setup | Anthropic (failure@20 reduction) | this run |
|---|---|---|
| contextual embeddings + contextual BM25 | 49% (5.7% → 2.9%) | +100% (1.3% → 0.0%; 1.0 → 0.0 of 75 questions) |
| the same plus reranking | 67% (5.7% → 1.9%) | +100% (1.3% → 0.0%; 1.0 → 0.0 of 75 questions) |

This is context, not a replication ([source](https://www.anthropic.com/engineering/contextual-retrieval)). The offline context is deterministic (document title, heading path and the section's first sentence), not written by an LLM (chunk context sources: deterministic: 66). The embedder is `BAAI/bge-small-en-v1.5`, run on this machine. The reranker is BM25 and scores the text the retriever indexed, context included. It receives 40 candidates, not 150.

### A/B with `retrivex-hash-384`

Commit d6d0353, 2026-12-24T08:32:59+00:00.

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

#### Failure@20 by group (hybrid arms)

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

#### Next to Anthropic's published reductions

| setup | Anthropic (failure@20 reduction) | this run |
|---|---|---|
| contextual embeddings + contextual BM25 | 49% (5.7% → 2.9%) | +36% (7.3% → 4.7%; 5.5 → 3.5 of 75 questions) |
| the same plus reranking | 67% (5.7% → 1.9%) | +100% (1.3% → 0.0%; 1.0 → 0.0 of 75 questions) |

This is context, not a replication ([source](https://www.anthropic.com/engineering/contextual-retrieval)). The offline context is deterministic (document title, heading path and the section's first sentence), not written by an LLM (chunk context sources: deterministic: 66). The embedder is a hash, not a semantic model. The reranker is BM25 and scores the text the retriever indexed, context included. It receives 40 candidates, not 150.
