# Recommender calibration

- Commit ea55d2f, generated 2026-12-23T22:30:18+00:00.
- Embeddings {'BAAI/bge-small-en-v1.5': 'local'}, LLM fake; labels agent-curated (not human labels).
- Corpus: corpus, questions: golden.jsonl.

## Headline (without the stubbed LLM reranker)

48 cells per group (`llm_pointwise` reranker cells left out).

| choice | best (ties count) | top-3 | mean regret | max regret |
|---|---|---|---|---|
| Recommender, exactly as recommended | 0/4 | 0/4 | 0.192 | 0.268 |
| Recommender, nearest grid cell | 0/4 | 0/4 | 0.159 | 0.213 |
| Fixed default: recursive 512/50, hybrid, no reranker | 1/4 | 3/4 | 0.029 | 0.085 |
| Random grid cell (expected) | 0.08/4 | 0.25/4 | 0.132 | n/a |

| group | recommended (chunking, retriever, reranker) | exact: MRR@10 (rank) | nearest cell: MRR@10 (rank) | fixed default: MRR@10 (rank) | best MRR@10 | cells at best |
|---|---|---|---|---|---|---|
| code | code_aware 400/0, hybrid, flashrank | 0.476 (49/49) | 0.545 (38/48) | 0.658 (7/48) | 0.744 | 1 |
| policy | heading_based 600/75, hybrid, flashrank | 0.638 (46/49) | 0.630 (47/48) | 0.816 (2/48) | 0.843 | 1 |
| support | heading_based 600/75, hybrid, flashrank | 0.737 (20/49) | 0.751 (14/48) | 0.856 (1/48) | 0.856 | 1 |
| technical | heading_based 600/75, hybrid, flashrank | 0.663 (40/49) | 0.722 (23/48) | 0.836 (2/48) | 0.840 | 1 |

By MRR within 2,000 retrieved characters:

| choice | best (ties count) | top-3 | mean regret | max regret |
|---|---|---|---|---|
| Recommender, exactly as recommended | 0/4 | 0/4 | 0.192 | 0.257 |
| Recommender, nearest grid cell | 0/4 | 0/4 | 0.165 | 0.214 |
| Fixed default: recursive 512/50, hybrid, no reranker | 2/4 | 3/4 | 0.022 | 0.064 |
| Random grid cell (expected) | 0.08/4 | 0.27/4 | 0.137 | n/a |

The same choices by MRR within 2,000 retrieved characters (the recommended and default chunk sizes differ, so compare these as well):

| group | exact: MRR@2000c (rank) | nearest cell (rank) | fixed default (rank) | best MRR@2000c | cells at best |
|---|---|---|---|---|---|
| code | 0.454 (49/49) | 0.526 (40/48) | 0.647 (5/48) | 0.711 | 1 |
| policy | 0.630 (44/49) | 0.625 (44/48) | 0.816 (2/48) | 0.839 | 1 |
| support | 0.726 (20/49) | 0.736 (13/48) | 0.850 (1/48) | 0.850 | 1 |
| technical | 0.654 (40/49) | 0.683 (28/48) | 0.832 (1/48) | 0.832 | 1 |

Best cells (up to three of the tied ones):

- **code**: heading_based-1024, semantic, none
- **policy**: fixed-512/50, hybrid(a=0.7), none
- **support**: recursive-512/50, hybrid(a=0.7), none
- **technical**: fixed-512/50, hybrid(a=0.7), none

## Full grid

**The recommender picked the best config in 0/4 groups and a top-3 config in 0/4. Mean regret: 0.159 MRR@10 (largest 0.213).** These figures use the grid cell nearest to each recommendation; 4 of 4 recommendations had no exact cell in the grid. Run exactly as recommended, it is best in 0/4 and top-3 in 0/4, with mean regret 0.192. **Against a cell drawn at random from the grid (mean regret 0.126), the nearest cell is worse than chance (0.159) and the exact recommendation is worse than chance (0.192).** Each group has its own grid of 72 cells.

Rank is 1 + the number of cells with a strictly higher MRR@10, so tied cells share a rank; "best, untied" counts only groups where no other cell matches the recommended one.

| choice | best (ties count) | best, untied | top-3 | mean regret | max regret |
|---|---|---|---|---|---|
| Recommender, nearest grid cell | 0/4 | 0/4 | 0/4 | 0.159 | 0.213 |
| Recommender, exactly as recommended | 0/4 | 0/4 | 0/4 | 0.192 | 0.268 |
| Fixed default: recursive 512/50, hybrid, no reranker | 1/4 | 1/4 | 3/4 | 0.029 | 0.085 |
| Recommender, whole-corpus index | 0/4 | 0/4 | 0/4 | 0.173 | 0.209 |

Chance baseline: a cell drawn at random from the grid would be expected to be best in 0.06 of 4 groups and top-3 in 0.17, with mean regret 0.126. The whole-corpus row searches the same questions against all documents (a sensitivity check, not the headline).

### By group

| group | questions | recommended (chunking, retriever, reranker) | measured cell | exact | MRR@10 | best MRR@10 | regret | rank | tied with it | cells at best |
|---|---|---|---|---|---|---|---|---|---|---|
| code | 30 | code_aware 400/0, hybrid, flashrank | recursive-512/50, hybrid(a=0.7), bm25 | no | 0.545 | 0.744 | 0.199 | 62/72 | 0 | 1 |
| policy | 30 | heading_based 600/75, hybrid, flashrank | heading_based-1024, hybrid(a=0.7), bm25 | no | 0.630 | 0.843 | 0.213 | 71/72 | 0 | 1 |
| support | 30 | heading_based 600/75, hybrid, flashrank | heading_based-1024, hybrid(a=0.7), bm25 | no | 0.751 | 0.856 | 0.104 | 23/72 | 0 | 1 |
| technical | 30 | heading_based 600/75, hybrid, flashrank | heading_based-1024, hybrid(a=0.7), bm25 | no | 0.722 | 0.840 | 0.118 | 39/72 | 0 | 1 |

### The recommendation run exactly as recommended

Ranked among the grid cells plus itself. (`measured` in the recommend API ranks it without the stubbed cells, as the headline does.)

| group | configuration | MRR@10 | best MRR@10 | regret | rank |
|---|---|---|---|---|---|
| code | code_aware-400, hybrid(a=0.7), flashrank | 0.476 | 0.744 | 0.268 | 73/73 |
| policy | heading_based-600, hybrid(a=0.7), flashrank | 0.638 | 0.843 | 0.205 | 69/73 |
| support | heading_based-600, hybrid(a=0.7), flashrank | 0.737 | 0.856 | 0.119 | 32/73 |
| technical | heading_based-600, hybrid(a=0.7), flashrank | 0.663 | 0.840 | 0.177 | 62/73 |

### Best cells by group (up to three of the tied ones)

- **code** (1 at best): heading_based-1024, semantic, none
- **policy** (1 at best): fixed-512/50, hybrid(a=0.7), none
- **support** (1 at best): recursive-512/50, hybrid(a=0.7), none
- **technical** (1 at best): fixed-512/50, hybrid(a=0.7), none

### Where the grid could not measure the recommendation exactly

- **code**, chunking: recommended `code_aware 400/0`, measured `recursive 512/50`
- **policy**, chunking: recommended `heading_based 600/75`, measured `heading_based 1024/100`
- **support**, chunking: recommended `heading_based 600/75`, measured `heading_based 1024/100`
- **technical**, chunking: recommended `heading_based 600/75`, measured `heading_based 1024/100`

Recommended augmentations are not part of the grid, so none of them was measured:

- **code**: reranking: lost_in_middle
- **policy**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity
- **support**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity
- **technical**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity
