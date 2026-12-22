# Recommender calibration

- Commit b4ab1ae, generated 2026-12-22T09:11:30+00:00.
- Embeddings {'retrivex-hash-384': 'retrivex'}, LLM fake; labels agent-curated (not human labels).

**The recommender picked the best config in 0/4 groups and a top-3 config in 0/4. Mean regret: 0.128 MRR@10 (largest 0.196).** These figures use the grid cell nearest to each recommendation; 4 of 4 recommendations had no exact cell in the grid. Run exactly as recommended, it is best in 0/4 and top-3 in 0/4, with mean regret 0.150. **Against a cell drawn at random from the grid (mean regret 0.130), the nearest cell is no different from chance (0.128) and the exact recommendation is worse than chance (0.150).** Each group has its own grid of 72 cells.

Rank is 1 + the number of cells with a strictly higher MRR@10, so tied cells share a rank; "best, untied" counts only groups where no other cell matches the recommended one.

| choice | best (ties count) | best, untied | top-3 | mean regret | max regret |
|---|---|---|---|---|---|
| Recommender, nearest grid cell (headline) | 0/4 | 0/4 | 0/4 | 0.128 | 0.196 |
| Recommender, exactly as recommended | 0/4 | 0/4 | 0/4 | 0.150 | 0.264 |
| Fixed default: recursive 512/50, hybrid, no reranker | 0/4 | 0/4 | 0/4 | 0.183 | 0.231 |
| Recommender, whole-corpus index | 0/4 | 0/4 | 0/4 | 0.119 | 0.170 |

Chance baseline: a cell drawn at random from the grid would be expected to be best in 0.14 of 4 groups and top-3 in 0.31, with mean regret 0.130. The whole-corpus row searches the same questions against all documents (a sensitivity check, not the headline).

### By group

| group | questions | recommended (chunking, retriever, reranker) | measured cell | exact | MRR@10 | best MRR@10 | regret | rank | tied with it | cells at best |
|---|---|---|---|---|---|---|---|---|---|---|
| code | 15 | code_aware 200/0, hybrid, flashrank | recursive-512/50, hybrid(a=0.7), bm25 | no | 0.639 | 0.789 | 0.150 | 31/72 | 9 | 1 |
| policy | 19 | heading_based 512/50, hybrid, flashrank | heading_based-1024, hybrid(a=0.7), bm25 | no | 0.868 | 0.947 | 0.079 | 38/72 | 8 | 6 |
| support | 16 | paragraph 400/50, hybrid, flashrank | recursive-512/50, hybrid(a=0.7), bm25 | no | 0.773 | 0.969 | 0.196 | 60/72 | 2 | 1 |
| technical | 25 | heading_based 600/75, hybrid, flashrank | heading_based-1024, hybrid(a=0.7), bm25 | no | 0.893 | 0.980 | 0.087 | 13/72 | 7 | 2 |

### The recommendation run exactly as recommended

Ranked among the grid cells plus itself. This is what the recommend API reports as `measured`.

| group | configuration | MRR@10 | best MRR@10 | regret | rank |
|---|---|---|---|---|---|
| code | code_aware-200, hybrid(a=0.7), flashrank | 0.524 | 0.789 | 0.264 | 63/73 |
| policy | heading_based-512, hybrid(a=0.7), flashrank | 0.851 | 0.947 | 0.096 | 52/73 |
| support | paragraph-400, hybrid(a=0.7), flashrank | 0.818 | 0.969 | 0.151 | 42/73 |
| technical | heading_based-600, hybrid(a=0.7), flashrank | 0.893 | 0.980 | 0.087 | 13/73 |

### Best cells by group (up to three of the tied ones)

- **code** (1 at best): semantic-512, keyword, llm_pointwise
- **policy** (6 at best): recursive-1024/100, hybrid(a=0.7), llm_pointwise; recursive-1024/100, keyword, llm_pointwise; recursive-1024/100, mmr(lambda=0.5), llm_pointwise
- **support** (1 at best): semantic-512, keyword, llm_pointwise
- **technical** (2 at best): recursive-1024/100, keyword, none; recursive-1024/100, keyword, llm_pointwise

### Where the grid could not measure the recommendation exactly

- **code**, chunking: recommended `code_aware 200/0`, measured `recursive 512/50`
- **policy**, chunking: recommended `heading_based 512/50`, measured `heading_based 1024/100`
- **support**, chunking: recommended `paragraph 400/50`, measured `recursive 512/50`
- **technical**, chunking: recommended `heading_based 600/75`, measured `heading_based 1024/100`

Recommended augmentations are not part of the grid, so none of them was measured:

- **code**: reranking: lost_in_middle
- **policy**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity
- **support**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity
- **technical**: chunking: parent_child; retrieval: metadata_filter; reranking: lost_in_middle, diversity
