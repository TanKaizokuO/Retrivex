# Recommender calibration

- Commit 6edf82a, generated 2026-12-23T21:13:11+00:00.
- Embeddings {'retrivex-hash-384': 'retrivex'}, LLM fake; labels agent-curated (not human labels).
- Corpus: corpus, questions: acme.jsonl.

## Headline (without the stubbed LLM reranker)

48 cells per group (`llm_pointwise` reranker cells left out).

| choice | best (ties count) | top-3 | mean regret | max regret |
|---|---|---|---|---|
| Recommender, exactly as recommended | 0/4 | 0/4 | 0.095 | 0.120 |
| Recommender, nearest grid cell | 0/4 | 0/4 | 0.108 | 0.165 |
| Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 0/4 | 0.167 | 0.185 |
| Random grid cell (expected) | 0.12/4 | 0.29/4 | 0.134 | n/a |

| group | recommended (chunking, retriever, reranker) | exact: MRR@10 (rank) | nearest cell: MRR@10 (rank) | fixed default: MRR@10 (rank) | best MRR@10 | cells at best |
|---|---|---|---|---|---|---|
| code | code_aware 400/0, hybrid, flashrank | 0.663 (6/49) | 0.639 (8/48) | 0.558 (36/48) | 0.739 | 1 |
| policy | heading_based 512/50, hybrid, flashrank | 0.851 (28/49) | 0.868 (17/48) | 0.763 (37/48) | 0.947 | 1 |
| support | paragraph 400/50, hybrid, flashrank | 0.818 (23/49) | 0.773 (36/48) | 0.753 (41/48) | 0.938 | 3 |
| technical | heading_based 600/75, hybrid, flashrank | 0.893 (6/49) | 0.893 (6/48) | 0.860 (18/48) | 0.980 | 1 |

By MRR within 2,000 retrieved characters:

| choice | best (ties count) | top-3 | mean regret | max regret |
|---|---|---|---|---|
| Recommender, exactly as recommended | 0/4 | 0/4 | 0.097 | 0.120 |
| Recommender, nearest grid cell | 0/4 | 0/4 | 0.110 | 0.165 |
| Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 0/4 | 0.178 | 0.203 |
| Random grid cell (expected) | 0.12/4 | 0.29/4 | 0.148 | n/a |

The same choices by MRR within 2,000 retrieved characters (the recommended and default chunk sizes differ, so compare these as well):

| group | exact: MRR@2000c (rank) | nearest cell (rank) | fixed default (rank) | best MRR@2000c | cells at best |
|---|---|---|---|---|---|
| code | 0.663 (4/49) | 0.628 (8/48) | 0.541 (29/48) | 0.739 | 1 |
| policy | 0.842 (28/49) | 0.868 (15/48) | 0.754 (36/48) | 0.947 | 1 |
| support | 0.818 (21/49) | 0.773 (33/48) | 0.734 (40/48) | 0.938 | 3 |
| technical | 0.893 (6/49) | 0.893 (6/48) | 0.860 (18/48) | 0.980 | 1 |

Best cells (up to three of the tied ones):

- **code**: semantic-512, keyword, none
- **policy**: recursive-1024/100, keyword, none
- **support**: recursive-1024/100, hybrid(a=0.7), bm25; recursive-1024/100, mmr(lambda=0.5), bm25; recursive-1024/100, semantic, bm25
- **technical**: recursive-1024/100, keyword, none

## Full grid

**The recommender picked the best config in 0/4 groups and a top-3 config in 0/4. Mean regret: 0.128 MRR@10 (largest 0.196).** These figures use the grid cell nearest to each recommendation; 4 of 4 recommendations had no exact cell in the grid. Run exactly as recommended, it is best in 0/4 and top-3 in 0/4, with mean regret 0.115. **Against a cell drawn at random from the grid (mean regret 0.130), the nearest cell is no different from chance (0.128) and the exact recommendation is better than chance (0.115).** Each group has its own grid of 72 cells.

Rank is 1 + the number of cells with a strictly higher MRR@10, so tied cells share a rank; "best, untied" counts only groups where no other cell matches the recommended one.

| choice | best (ties count) | best, untied | top-3 | mean regret | max regret |
|---|---|---|---|---|---|
| Recommender, nearest grid cell | 0/4 | 0/4 | 0/4 | 0.128 | 0.196 |
| Recommender, exactly as recommended | 0/4 | 0/4 | 0/4 | 0.115 | 0.151 |
| Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 0/4 | 0/4 | 0.188 | 0.231 |
| Recommender, whole-corpus index | 0/4 | 0/4 | 0/4 | 0.119 | 0.170 |

Chance baseline: a cell drawn at random from the grid would be expected to be best in 0.14 of 4 groups and top-3 in 0.31, with mean regret 0.130. The whole-corpus row searches the same questions against all documents (a sensitivity check, not the headline).

### By group

| group | questions | recommended (chunking, retriever, reranker) | measured cell | exact | MRR@10 | best MRR@10 | regret | rank | tied with it | cells at best |
|---|---|---|---|---|---|---|---|---|---|---|
| code | 15 | code_aware 400/0, hybrid, flashrank | recursive-512/50, hybrid(a=0.7), bm25 | no | 0.639 | 0.789 | 0.150 | 31/72 | 9 | 1 |
| policy | 19 | heading_based 512/50, hybrid, flashrank | heading_based-1024, hybrid(a=0.7), bm25 | no | 0.868 | 0.947 | 0.079 | 38/72 | 8 | 6 |
| support | 16 | paragraph 400/50, hybrid, flashrank | recursive-512/50, hybrid(a=0.7), bm25 | no | 0.773 | 0.969 | 0.196 | 60/72 | 2 | 1 |
| technical | 25 | heading_based 600/75, hybrid, flashrank | heading_based-1024, hybrid(a=0.7), bm25 | no | 0.893 | 0.980 | 0.087 | 14/72 | 7 | 2 |

### The recommendation run exactly as recommended

Ranked among the grid cells plus itself. (`measured` in the recommend API ranks it without the stubbed cells, as the headline does.)

| group | configuration | MRR@10 | best MRR@10 | regret | rank |
|---|---|---|---|---|---|
| code | code_aware-400, hybrid(a=0.7), flashrank | 0.663 | 0.789 | 0.126 | 22/73 |
| policy | heading_based-512, hybrid(a=0.7), flashrank | 0.851 | 0.947 | 0.096 | 52/73 |
| support | paragraph-400, hybrid(a=0.7), flashrank | 0.818 | 0.969 | 0.151 | 42/73 |
| technical | heading_based-600, hybrid(a=0.7), flashrank | 0.893 | 0.980 | 0.087 | 14/73 |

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
