# Held-out test of the recommender

Generated from `bench/results/heldout_comparison.json` by `retrivex bench heldout-report`. Do not edit by hand.

The rules were fixed at commit cda1835 before this set was opened. In 3 of 4 groups they recommend the fixed default itself, so there this test cannot separate the two.

On documents it was not tuned on, the recommender's mean MRR@10 is higher in these 4 groups than that of a randomly chosen configuration (+0.085, 95% interval +0.021 to +0.122; too few groups for a reliable interval).

It is not shown to beat always using the default (-0.019, -0.056 to +0.000; too few groups for a reliable interval); using the default is as good a choice on this evidence.

With the R4 change, mean MRR@10 is higher in these 4 groups than with the previous rules (+0.144, +0.113 to +0.176; too few groups for a reliable interval).

## Arms

| arm | groups | mean MRR@10 | mean regret | top-1 | top-3 |
|---|---|---|---|---|---|
| Recommender (R4 rules) | 4 | 0.773 | 0.048 | 1 | 3 |
| Previous rules (R3) | 4 | 0.629 | 0.192 | 0 | 0 |
| Fixed default: recursive 512/50, hybrid, no reranker | 4 | 0.792 | 0.029 | 1 | 3 |
| Random headline-grid cell (expected value) | 4 | 0.688 | 0.132 | 0.08 | 0.25 |

Regret is against one best per group for every arm: the 48 headline grid cells plus the exact R4 and R3 cells. The headline figures in the two `results.json` files take the best over the grid and one recommendation, so they can differ slightly.

## Differences

| R4 rules minus | groups | mean difference | 95% interval, resampling groups | 95% interval, resampling questions | won / tied / lost | verdict |
|---|---|---|---|---|---|---|
| random cell | 4 | +0.085 | +0.021 to +0.122 (too few groups for a reliable interval) | — | 3 / 0 / 1 | higher |
| fixed default | 4 | -0.019 | -0.056 to +0.000 (too few groups for a reliable interval) | -0.046 to +0.008 | 0 / 3 / 1 | not distinguished |
| previous rules | 4 | +0.144 | +0.113 to +0.176 (too few groups for a reliable interval) | +0.087 to +0.202 | 4 / 0 / 0 | higher |

The same by MRR within 2,000 retrieved characters (secondary, no verdict):

| R4 rules minus | mean difference | 95% interval, resampling groups | won / tied / lost |
|---|---|---|---|
| random cell | +0.096 | +0.031 to +0.136 | 3 / 0 / 1 |
| fixed default | -0.019 | -0.056 to +0.000 | 0 / 3 / 1 |
| previous rules | +0.151 | +0.121 to +0.182 | 4 / 0 / 0 |

## By group

MRR@10 per group, embeddings `BAAI/bge-small-en-v1.5`.

| group | questions | R4 recommends | R3 recommends | R4 | R3 | default | random | best |
|---|---|---|---|---|---|---|---|---|
| code | 30 | code_aware 400/0, hybrid, none | code_aware 400/0, hybrid, flashrank | 0.584 | 0.476 | 0.658 | 0.592 | 0.744 |
| policy | 30 | recursive 512/50, hybrid, none | heading_based 600/75, hybrid, flashrank | 0.816 | 0.638 | 0.816 | 0.707 | 0.843 |
| support | 30 | recursive 512/50, hybrid, none | heading_based 600/75, hybrid, flashrank | 0.856 | 0.737 | 0.856 | 0.729 | 0.856 |
| technical | 30 | recursive 512/50, hybrid, none | heading_based 600/75, hybrid, flashrank | 0.836 | 0.663 | 0.836 | 0.726 | 0.840 |

Whole-corpus index, the grid cell nearest to each recommendation (listed, not interpreted):

| group | R4 | R3 |
|---|---|---|
| code | 0.478 | 0.430 |
| policy | 0.714 | 0.546 |
| support | 0.838 | 0.701 |
| technical | 0.816 | 0.668 |

## Exclusions

No question was left out.

## Limitations

Documents and questions were written by an AI agent, not by users, and the author had seen the repository's default settings (512/50, hybrid) in CLAUDE.md/AGENTS.md, which could favour the default and therefore R4; 4 groups from one author; short documents; one small embedder; in-memory search, not Postgres; no language model or cross-encoder; augmentations not measured; only the 48-cell grid defines "best" and "random".

## Commits and fingerprint

- Rules under test: commit cda1835 (tag `review/R4`), rules revision 3. Previous rules: tag `review/R3`, rules revision 2.
- Measured with commit ea55d2f (R4) and ea55d2f (R3).
- Set fingerprint (SHA-256): `29311434c83255040dc12dfb2fea00deb8891a08344e3038c1ac447d19e56cda`.
- Corpus SHA-256 `0af58bbe2df0963c809b58dbddd945b2e32ce9e1efd5f9910c42bf2d62305ddd`, questions SHA-256 `0a7ef056dd7e4866847c21cea38f925c01765c1e5193b6524e8597dbd6609b9e`.

No rule was changed because of this result. The set has now been used, and is no longer held out.
