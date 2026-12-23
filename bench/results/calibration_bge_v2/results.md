# Recommender calibration

- Commit 6edf82a, generated 2026-12-23T21:13:35+00:00.
- Embeddings {'BAAI/bge-small-en-v1.5': 'local'}, LLM fake; labels agent-curated (not human labels).
- Corpus: corpus, questions: acme.jsonl.

## Headline (without the stubbed LLM reranker)

48 cells per group (`llm_pointwise` reranker cells left out).

| choice | best (ties count) | top-3 | mean regret | max regret |
|---|---|---|---|---|
| Recommender, exactly as recommended | 0/4 | 0/4 | 0.115 | 0.149 |
| Recommender, nearest grid cell | 0/4 | 0/4 | 0.128 | 0.165 |
| Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 1/4 | 0.044 | 0.059 |
| Random grid cell (expected) | 0.12/4 | 0.33/4 | 0.104 | n/a |

| group | recommended (chunking, retriever, reranker) | exact: MRR@10 (rank) | nearest cell: MRR@10 (rank) | fixed default: MRR@10 (rank) | best MRR@10 | cells at best |
|---|---|---|---|---|---|---|
| code | code_aware 400/0, hybrid, flashrank | 0.663 (13/49) | 0.639 (16/48) | 0.682 (10/48) | 0.741 | 1 |
| policy | heading_based 512/50, hybrid, flashrank | 0.851 (42/49) | 0.868 (31/48) | 0.961 (8/48) | 1.000 | 1 |
| support | paragraph 400/50, hybrid, flashrank | 0.818 (34/49) | 0.773 (44/48) | 0.882 (19/48) | 0.938 | 3 |
| technical | heading_based 600/75, hybrid, flashrank | 0.888 (23/49) | 0.888 (23/48) | 0.980 (2/48) | 1.000 | 1 |

By MRR within 2,000 retrieved characters:

| choice | best (ties count) | top-3 | mean regret | max regret |
|---|---|---|---|---|
| Recommender, exactly as recommended | 0/4 | 0/4 | 0.112 | 0.158 |
| Recommender, nearest grid cell | 0/4 | 0/4 | 0.126 | 0.165 |
| Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 1/4 | 0.043 | 0.062 |
| Random grid cell (expected) | 0.12/4 | 0.31/4 | 0.108 | n/a |

The same choices by MRR within 2,000 retrieved characters (the recommended and default chunk sizes differ, so compare these as well):

| group | exact: MRR@2000c (rank) | nearest cell (rank) | fixed default (rank) | best MRR@2000c | cells at best |
|---|---|---|---|---|---|
| code | 0.663 (8/49) | 0.628 (18/48) | 0.672 (7/48) | 0.722 | 1 |
| policy | 0.842 (42/49) | 0.868 (30/48) | 0.961 (8/48) | 1.000 | 1 |
| support | 0.818 (34/49) | 0.773 (44/48) | 0.875 (17/48) | 0.938 | 3 |
| technical | 0.888 (23/49) | 0.888 (23/48) | 0.980 (2/48) | 1.000 | 1 |

Best cells (up to three of the tied ones):

- **code**: fixed-512/50, hybrid(a=0.7), none
- **policy**: recursive-1024/100, hybrid(a=0.7), none
- **support**: recursive-1024/100, semantic, bm25; recursive-1024/100, mmr(lambda=0.5), bm25; recursive-1024/100, hybrid(a=0.7), bm25
- **technical**: recursive-1024/100, hybrid(a=0.7), none

## Full grid

**The recommender picked the best config in 0/4 groups and a top-3 config in 0/4. Mean regret: 0.146 MRR@10 (largest 0.196).** These figures use the grid cell nearest to each recommendation; 4 of 4 recommendations had no exact cell in the grid. Run exactly as recommended, it is best in 0/4 and top-3 in 0/4, with mean regret 0.133. **Against a cell drawn at random from the grid (mean regret 0.103), the nearest cell is worse than chance (0.146) and the exact recommendation is worse than chance (0.133).** Each group has its own grid of 72 cells.

Rank is 1 + the number of cells with a strictly higher MRR@10, so tied cells share a rank; "best, untied" counts only groups where no other cell matches the recommended one.

| choice | best (ties count) | best, untied | top-3 | mean regret | max regret |
|---|---|---|---|---|---|
| Recommender, nearest grid cell | 0/4 | 0/4 | 0/4 | 0.146 | 0.196 |
| Recommender, exactly as recommended | 0/4 | 0/4 | 0/4 | 0.133 | 0.151 |
| Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 0/4 | 1/4 | 0.062 | 0.102 |
| Recommender, whole-corpus index | 0/4 | 0/4 | 0/4 | 0.159 | 0.217 |

Chance baseline: a cell drawn at random from the grid would be expected to be best in 0.12 of 4 groups and top-3 in 0.35, with mean regret 0.103. The whole-corpus row searches the same questions against all documents (a sensitivity check, not the headline).

### By group

| group | questions | recommended (chunking, retriever, reranker) | measured cell | exact | MRR@10 | best MRR@10 | regret | rank | tied with it | cells at best |
|---|---|---|---|---|---|---|---|---|---|---|
| code | 15 | code_aware 400/0, hybrid, flashrank | recursive-512/50, hybrid(a=0.7), bm25 | no | 0.639 | 0.783 | 0.144 | 40/72 | 8 | 1 |
| policy | 19 | heading_based 512/50, hybrid, flashrank | heading_based-1024, hybrid(a=0.7), bm25 | no | 0.868 | 1.000 | 0.132 | 54/72 | 6 | 1 |
| support | 16 | paragraph 400/50, hybrid, flashrank | recursive-512/50, hybrid(a=0.7), bm25 | no | 0.773 | 0.969 | 0.196 | 68/72 | 2 | 6 |
| technical | 25 | heading_based 600/75, hybrid, flashrank | heading_based-1024, hybrid(a=0.7), bm25 | no | 0.888 | 1.000 | 0.112 | 42/72 | 1 | 1 |

### The recommendation run exactly as recommended

Ranked among the grid cells plus itself. (`measured` in the recommend API ranks it without the stubbed cells, as the headline does.)

| group | configuration | MRR@10 | best MRR@10 | regret | rank |
|---|---|---|---|---|---|
| code | code_aware-400, hybrid(a=0.7), flashrank | 0.663 | 0.783 | 0.120 | 36/73 |
| policy | heading_based-512, hybrid(a=0.7), flashrank | 0.851 | 1.000 | 0.149 | 66/73 |
| support | paragraph-400, hybrid(a=0.7), flashrank | 0.818 | 0.969 | 0.151 | 54/73 |
| technical | heading_based-600, hybrid(a=0.7), flashrank | 0.888 | 1.000 | 0.112 | 42/73 |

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
