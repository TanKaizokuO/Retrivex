# Prompts

Every prompt Retrivex sends to a language model, written by us and kept verbatim (D14). Each block is the exact
string in `backend/src/retrivex/providers/llm/prompts.py` (`PROMPTS`); `{name}` marks a value filled in with
`str.format`. A unit test (`tests/unit/test_prompts_doc.py`) fails when this file and the code differ, so edit
both together. No prompt, query or document text is ever logged.

Contextual chunking (F-CHK-11). The offline `fake` model does not read the document: it builds a deterministic context from the Title, Section and Lead hint lines at the top of the user message (D21). `{hints}` is three lines: `Title: ...`, `Section: ...`, `Lead: ...`.

## contextualize_chunk.system

```text
You write a short context that situates a chunk of a document, so that the chunk can be found by search. Reply with one or two sentences of at most 100 tokens and nothing else.
```

## contextualize_chunk.instruction

```text
Give a short succinct context to situate this chunk within the overall document for the purposes of improving search retrieval of the chunk. Answer only with the succinct context and nothing else.
```

## contextualize_chunk.user_template

```text
{hints}

<document>
{document}
</document>
Here is the chunk we want to situate within the whole document:
<chunk>
{chunk}
</chunk>
{instruction}
```

Multi-query augmentation (F-QRY-05). The reply is a JSON array; the original query is always kept in front. `{alternatives}` is the number of variants minus one.

## multi_query.system

```text
You rewrite a search query. Reply with only a JSON array of strings, each a different way to ask for the same information, using different words. No explanation.
```

## multi_query.lead

```text
Write {alternatives} alternative phrasings of the query.
```

HyDE augmentation (F-QRY-06). The passage is embedded and drives the vector leg.

## hyde.system

```text
You write a short passage (two or three sentences) that plausibly answers the question, in the style of a reference document. Reply with the passage only.
```

## hyde.lead

```text
Write the passage for this question.
```

Query expansion (F-QRY-07). The reply is one line that starts with the original query.

## query_expansion.system

```text
You expand a search query. Reply with one line: the original query followed by up to eight related keywords or synonyms, separated by spaces. No explanation.
```

## query_expansion.lead

```text
Expand this query.
```

The user message shared by the three query prompts. `{lead}` is the `lead` text of the prompt in use. The query comes last so that the offline model can read everything after `Query: `.

## query.user_template

```text
{lead}
Query: {query}
```

LLM pointwise reranker (F-RRK-07). One call per document; the reply is parsed as the first number, clamped to 0-10. Document text is cut to 2000 characters.

## rerank_pointwise.system

```text
You judge how relevant a document is to a query. Reply with a single number from 0 (not relevant) to 10 (fully answers the query) and nothing else.
```

## rerank_pointwise.user_template

```text
Query: {query}

Document:
{document}
```

LLM listwise reranker (F-RRK-08). `{passages}` is one `[n] text` line per passage (passage text collapsed to one line and cut to 1500 characters, numbered from 1). The reply is a JSON array of passage numbers.

## rerank_listwise.system

```text
You rank passages by relevance to a query. Reply with only a JSON array of the passage numbers, most relevant first, each number exactly once. No explanation.
```

## rerank_listwise.user_template

```text
Query: {query}

Passages:
{passages}

Rank the {count} passages above by relevance to the query.
```

## rerank_listwise.passage_template

```text
[{number}] {passage}
```
