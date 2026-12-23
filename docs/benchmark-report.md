# Retrivex benchmark report

Generated from `bench/results/{calibration*,contextual_ab*}/results.json` by `retrivex bench calibrate` and `retrivex bench ab`. Do not edit by hand.

## Result

**With `BAAI/bge-small-en-v1.5` embeddings and the corrected rules, the recommender run exactly as recommended does worse than a random grid cell and does worse than the fixed default.** Mean regret in MRR@10: recommender 0.115, random 0.104, fixed default 0.044. It picks the best config in 0/4 groups (chance 0.12) and a top-3 config in 0/4 (chance 0.31). The grid cell nearest to each recommendation (mean regret 0.128) does worse than a random cell and does worse than the fixed default. A difference of 0.01 or less counts as no difference. With 4 groups and no significance test, this describes these numbers and nothing wider.

With `retrivex-hash-384` the corrected rules give a recommendation that beats a random cell and beats the fixed default (0.095 against 0.134 and 0.162).

Every calibration run over the headline grid (the grid without the stubbed LLM reranker: 48 cells per group). Rules "original" and "corrected" differ only in the short-document modifier.

| embedder | rules | choice | best (ties count) | top-3 | mean regret | max regret |
|---|---|---|---|---|---|---|
| `BAAI/bge-small-en-v1.5` | corrected | Recommender, exactly as recommended | 0/4 | 0/4 | 0.115 | 0.149 |
| `BAAI/bge-small-en-v1.5` | corrected | Recommender, nearest grid cell | 0/4 | 0/4 | 0.128 | 0.165 |
| `BAAI/bge-small-en-v1.5` | corrected | Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 1/4 | 0.044 | 0.059 |
| `BAAI/bge-small-en-v1.5` | corrected | Random grid cell (expected) | 0.12/4 | 0.31/4 | 0.104 | n/a |
| `BAAI/bge-small-en-v1.5` | original | Recommender, exactly as recommended | 0/4 | 0/4 | 0.161 | 0.262 |
| `BAAI/bge-small-en-v1.5` | original | Recommender, nearest grid cell | 0/4 | 0/4 | 0.128 | 0.165 |
| `BAAI/bge-small-en-v1.5` | original | Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 1/4 | 0.044 | 0.059 |
| `BAAI/bge-small-en-v1.5` | original | Random grid cell (expected) | 0.12/4 | 0.31/4 | 0.104 | n/a |
| `retrivex-hash-384` | corrected | Recommender, exactly as recommended | 0/4 | 0/4 | 0.095 | 0.120 |
| `retrivex-hash-384` | corrected | Recommender, nearest grid cell | 0/4 | 0/4 | 0.108 | 0.165 |
| `retrivex-hash-384` | corrected | Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 0/4 | 0.162 | 0.185 |
| `retrivex-hash-384` | corrected | Random grid cell (expected) | 0.12/4 | 0.29/4 | 0.134 | n/a |
| `retrivex-hash-384` | original | Recommender, exactly as recommended | 0/4 | 0/4 | 0.129 | 0.214 |
| `retrivex-hash-384` | original | Recommender, nearest grid cell | 0/4 | 0/4 | 0.108 | 0.165 |
| `retrivex-hash-384` | original | Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 0/4 | 0.162 | 0.185 |
| `retrivex-hash-384` | original | Random grid cell (expected) | 0.12/4 | 0.29/4 | 0.134 | n/a |

## Read this first

- **Real embedder** (`BAAI/bge-small-en-v1.5`): a small local model, run on a CPU, with the query instruction of its model card. One model; others may rank cells differently.
- **Hash embedder** (`retrivex-hash-384`): token hashing, not a semantic model. It favours lexical overlap, so its numbers say little about real embedding models.
- **Fake LLM**: an offline stub stands in wherever a language model would run. No real LLM was called, so cells reranked by `llm_pointwise` are left out of the headline.
- **No cross-encoder** was run, and the recommender was told none is available, so it recommends `flashrank` (BM25). With the `local` extra installed the product recommends a cross-encoder instead, which these runs do not measure.
- **Labels are agent-curated**, not human: the corpus and the golden questions were written by coding agents for this project, with verbatim evidence quotes.
- **Small corpus and groups**: code 15 questions / 2 documents / 4,005 characters, policy 19 questions / 2 documents / 5,186 characters, support 16 questions / 3 documents / 5,067 characters, technical 25 questions / 2 documents / 7,405 characters. One question moves a group's MRR by several hundredths, and many cells tie. Rank is 1 + the number of cells with a strictly higher MRR@10, so tied cells share the better rank.
- **In-sample**: the rules and these results share one corpus, and the `measured` block the recommend API attaches comes from it. This is not independent validation.

## Recommender calibration

For each group: analyse its documents as a project would be, take the rule engine's recommendation (priority accuracy, budget moderate), run the whole sweep grid on those documents and that group's questions, and see where the recommendation lands, both as the nearest grid cell and run exactly as recommended.

### By group: `BAAI/bge-small-en-v1.5`, corrected rules

Commit 9000884, 2026-12-23T13:01:36+00:00.

| group | recommended (chunking, retriever, reranker) | exact: MRR@10 (rank) | nearest cell: MRR@10 (rank) | fixed default: MRR@10 (rank) | best MRR@10 | cells at best |
|---|---|---|---|---|---|---|
| code | code_aware 400/0, hybrid, flashrank | 0.663 (13/49) | 0.639 (16/48) | 0.682 (10/48) | 0.741 | 1 |
| policy | heading_based 512/50, hybrid, flashrank | 0.851 (42/49) | 0.868 (31/48) | 0.961 (8/48) | 1.000 | 1 |
| support | paragraph 400/50, hybrid, flashrank | 0.818 (34/49) | 0.773 (44/48) | 0.882 (19/48) | 0.938 | 3 |
| technical | heading_based 600/75, hybrid, flashrank | 0.888 (22/49) | 0.888 (22/48) | 0.980 (2/48) | 1.000 | 1 |

### By group: `retrivex-hash-384`, corrected rules

Commit 9000884, 2026-12-23T13:01:14+00:00.

| group | recommended (chunking, retriever, reranker) | exact: MRR@10 (rank) | nearest cell: MRR@10 (rank) | fixed default: MRR@10 (rank) | best MRR@10 | cells at best |
|---|---|---|---|---|---|---|
| code | code_aware 400/0, hybrid, flashrank | 0.663 (6/49) | 0.639 (8/48) | 0.558 (36/48) | 0.739 | 1 |
| policy | heading_based 512/50, hybrid, flashrank | 0.851 (28/49) | 0.868 (17/48) | 0.763 (37/48) | 0.947 | 1 |
| support | paragraph 400/50, hybrid, flashrank | 0.818 (23/49) | 0.773 (36/48) | 0.753 (41/48) | 0.938 | 3 |
| technical | heading_based 600/75, hybrid, flashrank | 0.893 (5/49) | 0.893 (5/48) | 0.880 (14/48) | 0.980 | 1 |

## The short-document modifier: before and after

F-SUG-04 takes 200 characters off the chunk size when the text holds under 500 words. Corrected: a `code_aware` choice is no longer made smaller, because the chunker then splits definitions, the same harm that already protects it from a change of method. The input is still the word total of the whole corpus. The reasoning is in `docs/build-log.md` (P22b), written before these runs. The correction was prompted by the P22 result for the code group on this same corpus, so "after" is not an independent test of it.

| embedder | group | recommended before | recommended after | exact before: MRR@10 (rank) | exact after: MRR@10 (rank) |
|---|---|---|---|---|---|
| `BAAI/bge-small-en-v1.5` | code | code_aware 200/0, hybrid, flashrank | code_aware 400/0, hybrid, flashrank | 0.479 (49/49) | 0.663 (13/49) |
| `BAAI/bge-small-en-v1.5` | policy | heading_based 512/50, hybrid, flashrank | unchanged | 0.851 (42/49) | 0.851 (42/49) |
| `BAAI/bge-small-en-v1.5` | support | paragraph 400/50, hybrid, flashrank | unchanged | 0.818 (34/49) | 0.818 (34/49) |
| `BAAI/bge-small-en-v1.5` | technical | heading_based 600/75, hybrid, flashrank | unchanged | 0.888 (22/49) | 0.888 (22/49) |
| `retrivex-hash-384` | code | code_aware 200/0, hybrid, flashrank | code_aware 400/0, hybrid, flashrank | 0.524 (39/49) | 0.663 (6/49) |
| `retrivex-hash-384` | policy | heading_based 512/50, hybrid, flashrank | unchanged | 0.851 (28/49) | 0.851 (28/49) |
| `retrivex-hash-384` | support | paragraph 400/50, hybrid, flashrank | unchanged | 0.818 (23/49) | 0.818 (23/49) |
| `retrivex-hash-384` | technical | heading_based 600/75, hybrid, flashrank | unchanged | 0.893 (5/49) | 0.893 (5/49) |

## Secondary: the full grid, stubbed reranker included

The `llm_pointwise` cells score with a stub, not a model. They are shown so the headline's exclusion can be checked.

### Full grid: `BAAI/bge-small-en-v1.5`, corrected rules

**The recommender picked the best config in 0/4 groups and a top-3 config in 0/4. Mean regret: 0.146 MRR@10 (largest 0.196).** These figures use the grid cell nearest to each recommendation; 4 of 4 recommendations had no exact cell in the grid. Run exactly as recommended, it is best in 0/4 and top-3 in 0/4, with mean regret 0.133. **Against a cell drawn at random from the grid (mean regret 0.103), the nearest cell is worse than chance (0.146) and the exact recommendation is worse than chance (0.133).** Each group has its own grid of 72 cells.

Rank is 1 + the number of cells with a strictly higher MRR@10, so tied cells share a rank; "best, untied" counts only groups where no other cell matches the recommended one.

| choice | best (ties count) | best, untied | top-3 | mean regret | max regret |
|---|---|---|---|---|---|
| Recommender, nearest grid cell | 0/4 | 0/4 | 0/4 | 0.146 | 0.196 |
| Recommender, exactly as recommended | 0/4 | 0/4 | 0/4 | 0.133 | 0.151 |
| Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 0/4 | 1/4 | 0.062 | 0.102 |
| Recommender, whole-corpus index | 0/4 | 0/4 | 0/4 | 0.154 | 0.199 |

Chance baseline: a cell drawn at random from the grid would be expected to be best in 0.12 of 4 groups and top-3 in 0.33, with mean regret 0.103. The whole-corpus row searches the same questions against all documents (a sensitivity check, not the headline).

### By group

| group | questions | recommended (chunking, retriever, reranker) | measured cell | exact | MRR@10 | best MRR@10 | regret | rank | tied with it | cells at best |
|---|---|---|---|---|---|---|---|---|---|---|
| code | 15 | code_aware 400/0, hybrid, flashrank | recursive-512/50, hybrid(a=0.7), bm25 | no | 0.639 | 0.783 | 0.144 | 40/72 | 8 | 1 |
| policy | 19 | heading_based 512/50, hybrid, flashrank | heading_based-1024, hybrid(a=0.7), bm25 | no | 0.868 | 1.000 | 0.132 | 54/72 | 6 | 1 |
| support | 16 | paragraph 400/50, hybrid, flashrank | recursive-512/50, hybrid(a=0.7), bm25 | no | 0.773 | 0.969 | 0.196 | 68/72 | 2 | 6 |
| technical | 25 | heading_based 600/75, hybrid, flashrank | heading_based-1024, hybrid(a=0.7), bm25 | no | 0.888 | 1.000 | 0.112 | 41/72 | 2 | 1 |

### The recommendation run exactly as recommended

Ranked among the grid cells plus itself. (`measured` in the recommend API ranks it without the stubbed cells, as the headline does.)

| group | configuration | MRR@10 | best MRR@10 | regret | rank |
|---|---|---|---|---|---|
| code | code_aware-400, hybrid(a=0.7), flashrank | 0.663 | 0.783 | 0.120 | 36/73 |
| policy | heading_based-512, hybrid(a=0.7), flashrank | 0.851 | 1.000 | 0.149 | 66/73 |
| support | paragraph-400, hybrid(a=0.7), flashrank | 0.818 | 0.969 | 0.151 | 54/73 |
| technical | heading_based-600, hybrid(a=0.7), flashrank | 0.888 | 1.000 | 0.112 | 41/73 |

### Best cells by group (up to three of the tied ones)

- **code** (1 at best): semantic-512, keyword, llm_pointwise
- **policy** (1 at best): recursive-1024/100, hybrid(a=0.7), none
- **support** (6 at best): fixed-512/50, hybrid(a=0.7), llm_pointwise; recursive-1024/100, mmr(lambda=0.5), llm_pointwise; fixed-512/50, semantic, llm_pointwise
- **technical** (1 at best): recursive-1024/100, hybrid(a=0.7), none

### Where the grid could not measure the recommendation exactly

- **code**, chunking: recommended `code_aware 400/0`, measured `recursive 512/50`
- **policy**, chunking: recommended `heading_based 512/50`, measured `heading_based 1024/100`
- **support**, chunking: recommended `paragraph 400/50`, measured `recursive 512/50`
- **technical**, chunking: recommended `heading_based 600/75`, measured `heading_based 1024/100`

Recommended augmentations are not part of the grid, so none of them was measured:

- **code**: reranking: lost_in_middle
- **policy**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity
- **support**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity
- **technical**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity

### Full grid: `retrivex-hash-384`, corrected rules

**The recommender picked the best config in 0/4 groups and a top-3 config in 0/4. Mean regret: 0.128 MRR@10 (largest 0.196).** These figures use the grid cell nearest to each recommendation; 4 of 4 recommendations had no exact cell in the grid. Run exactly as recommended, it is best in 0/4 and top-3 in 0/4, with mean regret 0.115. **Against a cell drawn at random from the grid (mean regret 0.130), the nearest cell is no different from chance (0.128) and the exact recommendation is better than chance (0.115).** Each group has its own grid of 72 cells.

Rank is 1 + the number of cells with a strictly higher MRR@10, so tied cells share a rank; "best, untied" counts only groups where no other cell matches the recommended one.

| choice | best (ties count) | best, untied | top-3 | mean regret | max regret |
|---|---|---|---|---|---|
| Recommender, nearest grid cell | 0/4 | 0/4 | 0/4 | 0.128 | 0.196 |
| Recommender, exactly as recommended | 0/4 | 0/4 | 0/4 | 0.115 | 0.151 |
| Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 0/4 | 0/4 | 0.183 | 0.231 |
| Recommender, whole-corpus index | 0/4 | 0/4 | 0/4 | 0.119 | 0.170 |

Chance baseline: a cell drawn at random from the grid would be expected to be best in 0.14 of 4 groups and top-3 in 0.31, with mean regret 0.130. The whole-corpus row searches the same questions against all documents (a sensitivity check, not the headline).

### By group

| group | questions | recommended (chunking, retriever, reranker) | measured cell | exact | MRR@10 | best MRR@10 | regret | rank | tied with it | cells at best |
|---|---|---|---|---|---|---|---|---|---|---|
| code | 15 | code_aware 400/0, hybrid, flashrank | recursive-512/50, hybrid(a=0.7), bm25 | no | 0.639 | 0.789 | 0.150 | 31/72 | 9 | 1 |
| policy | 19 | heading_based 512/50, hybrid, flashrank | heading_based-1024, hybrid(a=0.7), bm25 | no | 0.868 | 0.947 | 0.079 | 38/72 | 8 | 6 |
| support | 16 | paragraph 400/50, hybrid, flashrank | recursive-512/50, hybrid(a=0.7), bm25 | no | 0.773 | 0.969 | 0.196 | 60/72 | 2 | 1 |
| technical | 25 | heading_based 600/75, hybrid, flashrank | heading_based-1024, hybrid(a=0.7), bm25 | no | 0.893 | 0.980 | 0.087 | 13/72 | 7 | 2 |

### The recommendation run exactly as recommended

Ranked among the grid cells plus itself. (`measured` in the recommend API ranks it without the stubbed cells, as the headline does.)

| group | configuration | MRR@10 | best MRR@10 | regret | rank |
|---|---|---|---|---|---|
| code | code_aware-400, hybrid(a=0.7), flashrank | 0.663 | 0.789 | 0.126 | 22/73 |
| policy | heading_based-512, hybrid(a=0.7), flashrank | 0.851 | 0.947 | 0.096 | 52/73 |
| support | paragraph-400, hybrid(a=0.7), flashrank | 0.818 | 0.969 | 0.151 | 42/73 |
| technical | heading_based-600, hybrid(a=0.7), flashrank | 0.893 | 0.980 | 0.087 | 13/73 |

### Best cells by group (up to three of the tied ones)

- **code** (1 at best): semantic-512, keyword, llm_pointwise
- **policy** (6 at best): recursive-1024/100, hybrid(a=0.7), llm_pointwise; recursive-1024/100, keyword, llm_pointwise; recursive-1024/100, mmr(lambda=0.5), llm_pointwise
- **support** (1 at best): semantic-512, keyword, llm_pointwise
- **technical** (2 at best): recursive-1024/100, keyword, none; recursive-1024/100, keyword, llm_pointwise

### Where the grid could not measure the recommendation exactly

- **code**, chunking: recommended `code_aware 400/0`, measured `recursive 512/50`
- **policy**, chunking: recommended `heading_based 512/50`, measured `heading_based 1024/100`
- **support**, chunking: recommended `paragraph 400/50`, measured `recursive 512/50`
- **technical**, chunking: recommended `heading_based 600/75`, measured `heading_based 1024/100`

Recommended augmentations are not part of the grid, so none of them was measured:

- **code**: reranking: lost_in_middle
- **policy**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity
- **support**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity
- **technical**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity

## Contextual chunking A/B

Recursive 512/50 against the same chunks with a context prefix, over the whole corpus.

### A/B with `BAAI/bge-small-en-v1.5`

Commit a80e198, 2026-12-23T13:00:26+00:00.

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

This is context, not a replication ([source](https://www.anthropic.com/engineering/contextual-retrieval)). The offline context is deterministic (document title, heading path and the section's first sentence), not written by an LLM (chunk context sources: deterministic: 66). The embedder is `BAAI/bge-small-en-v1.5`, run on this machine. The reranker is BM25 and scores the chunk text **without** its context. It receives 40 candidates, not 150.

### A/B with `retrivex-hash-384`

Commit b4ab1ae, 2026-12-22T09:11:39+00:00.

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

#### Failure@20 by group (hybrid arms)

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

#### Next to Anthropic's published reductions

| setup | Anthropic (failure@20 reduction) | this run |
|---|---|---|
| contextual embeddings + contextual BM25 | 49% (5.7% → 2.9%) | +36% (9.3% → 6.0%; 7.0 → 4.5 of 75 questions) |
| the same plus reranking | 67% (5.7% → 1.9%) | +0% (1.3% → 1.3%; 1.0 → 1.0 of 75 questions) |

This is context, not a replication ([source](https://www.anthropic.com/engineering/contextual-retrieval)). The offline context is deterministic (document title, heading path and the section's first sentence), not written by an LLM (chunk context sources: deterministic: 66). The embedder is a hash, not a semantic model. The reranker is BM25 and scores the chunk text **without** its context. It receives 40 candidates, not 150.
