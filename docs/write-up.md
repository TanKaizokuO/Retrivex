# What retrieves best here, and should you trust the recommender?

Retrivex cuts documents into chunks, searches them for a question and gives the best ones to a
language model. Three choices decide much of what is found: how the documents are cut (chunking),
how the chunks are searched (retrieval) and whether the results are reordered afterwards
(reranking). Its recommender is a set of fixed rules that proposes these choices for a set of
documents. This report says what was measured about them, on a small corpus. It measures retrieval
only, not the answers of a language model.

## The short answer

<!-- generated:verdict -->
**The recommender is not shown to beat the fixed default (recursive 512/50, hybrid, no reranker). Use the default.** Held-out test, `BAAI/bge-small-en-v1.5` embeddings, 4 groups of documents: mean MRR@10 (higher is better) was 0.773 for the recommender and 0.792 for the default, a difference of -0.019. The recommender was higher in 0 groups, equal in 3 and lower in 1. In 3 of the 4 groups the recommendation is the default itself, so there the test cannot separate the two. Averaged over 4 groups, it was higher than a randomly chosen configuration (0.773 against 0.688; higher in 3 groups, equal in 0, lower in 1). With only 4 groups, no interval here is reliable.
<!-- /generated -->

- **Best combination on the calibration corpus:** recursive chunks of 1024 characters, hybrid
  search, no reranker. Its lead over the default is small and there are reasons not to trust it.
- **Does the recommender pick it?** No. It mostly recommends the default.
- **Does contextual chunking pay off?** These measurements do not show that it does.

## What was measured

**Calibration corpus** (`samples/corpus`, `samples/golden`): 9 documents in four groups, with 75
answerable questions (code 15, policy 19, support 16, technical 25). Coding agents wrote the
documents, the questions and the quotes that answer them. A chunk counts as relevant when it covers
at least half of such a quote ([decision D20](decisions.md)).

**Score:** MRR@10 is 1 divided by the position of the first relevant chunk in the top 10 (0 if
there is none), averaged over the questions. Higher is better. The **regret** of a choice is how
far it is below the best configuration of its group. Lower is better.

**Configurations:** chunkers, retrievers and rerankers are combined, and each combination is run on
each group by itself. The headline uses 48, without the language-model reranker, for which only a
stand-in model was run.

**Embedding models:** `BAAI/bge-small-en-v1.5`, a small local model, and `retrivex-hash-384`, which
hashes words into a vector and knows nothing about meaning.

**Search:** the benchmark searches in memory, the product in PostgreSQL. On one configuration
without a reranker the largest MRR@10 difference between the two was 0.014
([benchmark report](benchmark-report.md)).

**In-sample** means that the rules were chosen on the same documents that score them, so the figure
does not test them. Every figure from the calibration corpus is in-sample.

## 1. Which chunking, retrieval and reranking does best?

<!-- generated:best-cells -->
Mean MRR@10 over 4 groups, `BAAI/bge-small-en-v1.5` embeddings, 48 configurations (chunking, retrieval, reranker). In-sample: the highest of 48 on 4 small groups flatters itself.

| rank | configuration | mean MRR@10 |
|---|---|---|
| 1 | recursive-1024/100, hybrid(a=0.7), none | 0.900 |
| 2 | recursive-1024/100, keyword, none | 0.884 |
| 3 | recursive-512/50, hybrid(a=0.7), none (the fixed default) | 0.876 |
| 4 | semantic-512, hybrid(a=0.7), none | 0.872 |
| 5 | fixed-512/50, hybrid(a=0.7), none | 0.869 |

Caveats: the questions and their labels were written by AI agents, not by people; 9 documents and 75 answerable questions; the language model is a stub, so the configurations it would rerank are left out; the only real embedding model is one small local one, and `retrivex-hash-384` hashes tokens and is not a semantic model; search ran in memory, not in the product's Postgres (largest measured difference 0.014 MRR@10).
<!-- /generated -->

### Retrieval

With bge, hybrid search (words and meaning together) scored higher than semantic search in 17 of 24
paired cells, lower in 4, equal in 3; and higher than keyword search in 19, lower in 4, equal in 1.
With the hash, hybrid beat semantic search in all 24, but keyword search beat hybrid in 22.
Source: `bench/results/r4_evidence.json`; in-sample, four small groups, in-memory search.

### Reranking

BM25 reranking reorders the retrieved chunks by their words alone. Mean MRR@10 without and with
it, from the [benchmark report](benchmark-report.md):

| retriever | bge, none | bge, BM25 | hash, none | hash, BM25 |
|---|---|---|---|---|
| semantic | 0.857 | 0.811 | 0.707 | 0.809 |
| keyword | 0.840 | 0.794 | 0.840 | 0.794 |
| hybrid | 0.885 | 0.811 | 0.789 | 0.809 |
| MMR | 0.831 | 0.812 | 0.680 | 0.809 |

Caveats: in-sample; 75 questions written by agents, on 9 documents; in-memory search; the hash is
not a semantic model.

With bge, BM25 reranking lowered the score for every retriever. With the hash it raised it for
three of the four.

One cross-encoder, `bge-reranker-base`, was tried on the default chunks with hybrid search. Its
change in MRR@10 by group, in-sample:

| embedder | code | policy | support | technical |
|---|---|---|---|---|
| bge | +0.202 | -0.013 | +0.009 | -0.032 |
| hash | +0.325 | +0.184 | +0.138 | +0.088 |

Caveats: in-sample; one reranker; groups of 15 to 25 agent-written questions; in-memory search; the
hash is not a semantic model.

The median time per query was between 0.7 and 1.7 seconds in one run
(`bench/results/r4_evidence.json`). With bge there is one clear gain, in the group of 15 questions.
That is too little to say whether a cross-encoder pays off with a semantic embedder.

### Chunk size

The 1024-character chunks come first, but each group then has only 6 to 10 chunks, so the top 10
returns nearly all of them. Longer chunks also hand over more text. The table therefore also counts
only the first 2,000 retrieved characters (`@2000c`). It shows means over retrievers and rerankers,
with bge ([benchmark report](benchmark-report.md), chunk sizes).

| chunker | hit@5 | MRR@10 | hit@2000c | MRR@2000c |
|---|---|---|---|---|
| recursive 512/50 | 0.968 | 0.829 | 0.968 | 0.825 |
| recursive 1024/100 | 0.997 | 0.863 | 0.942 | 0.846 |

Caveats: in-sample; small indexes; agent-written questions; in-memory search. `hit` is the share of
questions with a relevant chunk in what was counted.

At equal text the larger chunks still put the first hit a little higher, but find a relevant chunk
for fewer questions. **Answer:** hybrid search without a reranker is the clearer result here. The
chunk size is not settled.

## 2. Does the recommender pick it?

<!-- generated:results -->
In-sample calibration: the rules were chosen on these same documents, so this table is not a test of the recommender. Mean regret in MRR@10 (the gap to the best configuration of each group; lower is better), 48 configurations per group.

| embedder | rules revision | groups | recommender | fixed default | random |
|---|---|---|---|---|---|
| `BAAI/bge-small-en-v1.5` | 3 | 4 | 0.029 | 0.044 | 0.104 |
| `retrivex-hash-384` | 3 | 4 | 0.109 | 0.167 | 0.134 |

Caveats: the questions and their labels were written by AI agents, not by people; 9 documents and 75 answerable questions; the language model is a stub, so the configurations it would rerank are left out of this table; the only real embedding model is one small local one, and `retrivex-hash-384` hashes tokens and is not a semantic model; search ran in memory, not in the product's Postgres (largest measured difference 0.014 MRR@10).
<!-- /generated -->

No. With bge it recommends the fixed default (recursive 512/50, hybrid, no reranker) in three of
the four groups, and code-aware chunks of 400 characters for the code group. It never recommends the
1024-character chunks. Run exactly as recommended, it was the best configuration in 1 of 4 groups
(a random pick: 0.12) and in the top three in 2 of 4 (random: 0.31), in-sample
([benchmark report](benchmark-report.md)). Its lead over the default comes from the code group
alone.

Earlier rules added a BM25 reranker. Their mean regret with bge was 0.115, against 0.104 for a
random configuration and 0.044 for the default: worse than picking at random. With the hash they
had 0.095, against 0.134 and 0.167. The rules were rewritten with these numbers in view
([build log](build-log.md), R4). With bge the regret fell to 0.029; with the hash it rose to 0.109.
All of this is in-sample, so it says nothing about other documents. That needed a separate test.

## 3. Does contextual chunking pay off?

Contextual chunking puts a short note about where a chunk comes from in front of it before it is
indexed.

<!-- generated:contextual -->
Contextual chunking against plain recursive chunks, same questions. The context is the document title, the heading path and the section's first sentence, not text written by a language model. failure@20 is 1 - recall@20 (lower is better); MRR@10 higher is better.

| embedder | retriever | reranker | failure@20 plain | failure@20 contextual | MRR@10 plain | MRR@10 contextual |
|---|---|---|---|---|---|---|
| `BAAI/bge-small-en-v1.5` | semantic | none | 1.3% † | 0.0% | 0.827 | 0.785 |
| `BAAI/bge-small-en-v1.5` | semantic | bm25 | 1.3% † | 0.0% | 0.743 | 0.770 |
| `BAAI/bge-small-en-v1.5` | keyword | none | 2.7% † | 0.0% | 0.784 | 0.795 |
| `BAAI/bge-small-en-v1.5` | keyword | bm25 | 2.7% † | 0.0% | 0.744 | 0.759 |
| `BAAI/bge-small-en-v1.5` | hybrid(a=0.7) | none | 1.3% † | 0.0% | 0.868 | 0.853 |
| `BAAI/bge-small-en-v1.5` | hybrid(a=0.7) | bm25 | 1.3% † | 0.0% | 0.762 | 0.759 |
| `retrivex-hash-384` | semantic | none | 15.3% | 12.0% | 0.601 | 0.647 |
| `retrivex-hash-384` | semantic | bm25 | 8.0% | 4.0% | 0.727 | 0.778 |
| `retrivex-hash-384` | keyword | none | 2.7% † | 0.0% | 0.784 | 0.795 |
| `retrivex-hash-384` | keyword | bm25 | 2.7% † | 0.0% | 0.744 | 0.759 |
| `retrivex-hash-384` | hybrid(a=0.7) | none | 7.3% | 4.7% | 0.703 | 0.738 |
| `retrivex-hash-384` | hybrid(a=0.7) | bm25 | 1.3% † | 0.0% | 0.777 | 0.790 |

† Plain chunks missed fewer than 5 questions, too few to compare failure rates.

Caveats: the questions and their labels were written by AI agents, not by people; 9 documents and 75 answerable questions; the language model is a stub and no configuration here uses it; the only real embedding model is one small local one, and `retrivex-hash-384` hashes tokens and is not a semantic model; search ran in memory, not in the product's Postgres (largest measured difference 0.014 MRR@10).
<!-- /generated -->

With bge, plain chunks already miss only one or two of the 75 questions in the top 20, so the
failure rate cannot tell the two apart. MRR@10 moves both ways: with no reranker it fell from 0.868
to 0.853 for hybrid search and from 0.827 to 0.785 for semantic search, and rose from 0.784 to
0.795 for keyword search. With the hash, hybrid search without a reranker went from 7.3% to 4.7%
failures and from 0.703 to 0.738 MRR@10.

**Answer:** not shown. There are 66 chunks, so the top 20 is almost a third of the index, and no
significance test was run. Nor does this test the published method in which a language model writes
the note.

## What was wrong before, and how it was found

The first results, at commit 8206876, were reviewed by reading the code behind them (round R1 in
the [build log](build-log.md)), and the same questions were run on both search backends. The largest
fault was in keyword search. PostgreSQL required **every** word of a question to be in a chunk; the
benchmark's own search accepted any word. On the 75 questions, keyword MRR@10 was 0.260 in
PostgreSQL against 0.784 in memory, and 52 questions returned nothing. The benchmark had measured a
search that the product did not run. Both now match any word, and a test bounds the gap between
them.

The review also found that MMR, which picks varied results from a set of candidates, was given no
more candidates than it returned, so a reranker saw the same chunks as after semantic search. A
second review, at commit eddb257, found that the number of candidates depended on the number of
results asked for: the product's top 5 differed from the benchmark's first 5 in 29 of 75 questions
(hybrid, hash, recursive 512/50). The [benchmark report](benchmark-report.md) lists these and the
smaller faults, with figures before and after.

The recommender's regret with bge did not change with these fixes. It came from its own rule, the
BM25 reranker.

## The held-out test

A second set tests the rules on documents nobody tuned on: 20 documents in four groups and 120
answerable questions about an invented parcel-locker company. An AI agent wrote it, and no human
checked it
([its note](../samples/holdout/README.md)). The method and the wording of each possible verdict
were written before the set was opened, the rules were fixed at commit cda1835, and the test was
run once ([build log](build-log.md), HOLDOUT).

<!-- generated:heldout -->
Held-out test, run once, `BAAI/bge-small-en-v1.5` embeddings, 4 groups of documents. Higher MRR@10 and lower regret are better.

| choice | groups | mean MRR@10 | mean regret |
|---|---|---|---|
| Recommender (rules revision 3) | 4 | 0.773 | 0.048 |
| Fixed default: recursive 512/50, hybrid, no reranker | 4 | 0.792 | 0.029 |
| Randomly chosen configuration (expected value) | 4 | 0.688 | 0.132 |
| Previous rules (revision 2) | 4 | 0.629 | 0.192 |

20 documents, 120 questions. Documents and questions were written by an AI agent, not by users, and the author had seen the repository's default settings (512/50, hybrid) in CLAUDE.md/AGENTS.md, which could favour the default and therefore R4; 4 groups from one author; short documents; one small embedder; search ran in memory, not in the product's Postgres (largest measured difference 0.014 MRR@10); no language model or cross-encoder; augmentations not measured; only the 48-cell grid defines "best" and "random".
<!-- /generated -->

The differences in mean MRR@10, with the recommender first, from the
[held-out report](heldout-report.md):

| compared with | difference | 95% interval over groups | higher / equal / lower |
|---|---|---|---|
| random configuration | +0.085 | +0.021 to +0.122 | 3 / 0 / 1 |
| fixed default | -0.019 | -0.056 to +0.000 | 0 / 3 / 1 |
| previous rules | +0.144 | +0.113 to +0.176 | 4 / 0 / 0 |

Caveats: with four groups none of these intervals is reliable; the limits of the set are those
under the table above.

The code group is the only one where the recommender left the default. There it scored 0.584 and
the default 0.658. In-sample, that same exception was the recommender's whole lead.

## What this can and cannot show

It **can** show that on four new groups of documents the current rules scored higher than a random
configuration and than the previous rules, and that no gain over the default was found.

It **cannot** show:

- **That the recommender and the default differ, or that they are equal.** In three of four groups
  they are the same configuration.
- **Anything about other kinds of documents.** One AI author wrote short documents and their
  questions, and had seen the default settings, which may favour the default.
- **Anything about other models or the product's database.** One small embedding model was used, no
  language model or cross-encoder, and search ran in memory.
- **Anything about the other advice.** The additions the recommender suggests, such as parent-child
  chunks or metadata filters, were not measured. "Best" and "random" refer only to the 48
  configurations that were run.
- **Anything about answer quality.** Only retrieval was scored.

The held-out set is now used and is in the repository. Testing a later change of the rules needs
new documents.

## What to do with this

Start with the default: recursive chunks of 512 characters with 50 overlap, hybrid search, no
reranker. Then write questions about your own documents, mark the passages that answer them, and
run a benchmark. For what the software itself does not handle well, see "Known limits" in
[architecture.md](architecture.md#known-limits).

## Checking the numbers

The result files are in `bench/results/`. The marked blocks in this page are written from them by
`cd backend && uv run retrivex docs`, and a unit test fails when they differ. The other figures are
copied by hand from the file named beside them; no test checks those.
