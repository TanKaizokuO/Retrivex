"""What the R4 benchmark measured, as the recommendation texts quote it.

Every figure that a user reads is a constant here and nowhere else.
`tests/unit/test_calibrate.py` checks each one against `bench/results/r4_evidence.json`. All of it
is in-sample: four groups of 15 to 25 agent-written questions, one neural embedding model, one
tested cross-encoder, a stub language model. The rules were chosen on these numbers. Pure.
"""

MEASURED_EMBEDDER = "bge-small-en-v1.5"
MEASURED_CROSS_ENCODER = "bge-reranker-base"

# MRR@10 of hybrid search over every chunker, without a reranker and with the BM25 rerank.
PLAIN_MRR = 0.885
BM25_MRR = 0.811
# Hybrid against semantic search: chunker and reranker pairs where hybrid scored higher.
HYBRID_BETTER_PAIRS = 17
RETRIEVAL_PAIRS = 24
# The code group at recursive 512/50, without and with the cross-encoder.
CODE_PLAIN_MRR = 0.68
CODE_CROSS_ENCODER_MRR = 0.88
# Median seconds a query on a CPU, rounded, over the four groups.
CROSS_ENCODER_SECONDS = (1, 2)

# Chunking rules that fired on the sample corpus and did not beat the default with the neural model;
# for some of them the offline hash embedder did better with the rule's chunker.
RULES_MEASURED = frozenset({"headings", "support_qa", "modifier_complex_structure"})
RULES_THE_HASH_FAVOURED = frozenset({"headings", "support_qa"})

DEFAULT_CHUNKING_REASON = (
    "Recursive 512/50 is the default. Only code-heavy content replaces it: our small benchmark "
    "with a neural embedding model did not show another chunking rule beating it."
)

# Put before the reason of what is listed beside "no reranker".
OPTIONAL_REORDERING = (
    "No reranker is recommended: this is an optional re-ordering, not measured, and it runs only "
    "if you send it as the rerank method."
)

CROSS_ENCODER_FINDING = (
    f"In our benchmark a cross-encoder ({MEASURED_CROSS_ENCODER}) helped on code "
    f"({CODE_PLAIN_MRR:.2f} to {CODE_CROSS_ENCODER_MRR:.2f}) and made no clear difference "
    f"elsewhere, at about {CROSS_ENCODER_SECONDS[0]} to {CROSS_ENCODER_SECONDS[1]} seconds a query "
    "on a CPU. Worth testing on your own questions."
)

_BM25_FINDING = (
    f"In our small benchmark (with {MEASURED_EMBEDDER}) a word-based rerank lowered MRR@10 from "
    f"{PLAIN_MRR:.3f} to {BM25_MRR:.3f}."
)

# Why each reranker is not picked after a neural embedding model.
NOT_PICKED_AFTER_NEURAL: dict[str, str] = {
    "bm25": f"bm25 reorders by words only. {_BM25_FINDING}",
    "flashrank": f"flashrank runs BM25 in this build and reorders by words only. {_BM25_FINDING}",
    "cascade": "A cascade starts with BM25, a word-based rerank, and its language-model stage was "
    f"only run as a stub. {_BM25_FINDING}",
    "cross_encoder": f"{CROSS_ENCODER_FINDING} The smaller model that cross_encoder runs was not "
    "measured.",
    "bge": CROSS_ENCODER_FINDING,
    "llm_pointwise": "llm_pointwise was not measured: only a stub language model ran in our "
    "benchmark.",
    "llm_listwise": "llm_listwise was not measured: only a stub language model ran in our "
    "benchmark.",
}


def no_reranker_reason(model: str) -> str:
    finding = _BM25_FINDING[0].lower() + _BM25_FINDING[1:]
    return f"No reranker: {model} already ranks by meaning, and {finding}"


def semantic_not_picked(corpus_size: str, diversity: float) -> str:
    return (
        "semantic is not picked from content signals: retrieval is always hybrid. In our small "
        f"benchmark (with {MEASURED_EMBEDDER}) hybrid scored higher than semantic search in "
        f"{HYBRID_BETTER_PAIRS} of {RETRIEVAL_PAIRS} chunker and reranker pairs. Here the corpus "
        f"is {corpus_size} and vocabulary_diversity is {diversity:g}."
    )


def unsupported_chunker(method: str, rule_id: str, signal: str) -> str:
    """Why a chunker that a rule or modifier suggested is not the pick."""
    start = f"{method} was suggested by {rule_id} ({signal}), but "
    if rule_id not in RULES_MEASURED:
        return start + "that rule has not been measured."
    text = (
        f"with a neural embedding model ({MEASURED_EMBEDDER}) it did not beat the default in our "
        "benchmark."
    )
    if rule_id in RULES_THE_HASH_FAVOURED:
        text += " The offline hash embedder did favour it."
    return start + text
