"""The paid-call estimate of a pipeline run. covers: F-PRJ-08, X-RL-01"""

import uuid
from typing import Any

from retrivex.config import Settings
from retrivex.db.models.project import Project
from retrivex.pipeline.build import linear_graph
from retrivex.pipeline.schema import RetrieverNode, retrieval_depth
from retrivex.services.call_estimates import DocumentFacts, pipeline_calls

PAID = Settings(llm_provider="openai_compat", llm_base_url="http://llm.invalid/v1")
FREE = Settings(llm_provider="fake")


def doc(**extra: Any) -> DocumentFacts:
    return DocumentFacts(id=uuid.uuid4(), chars=4000, **extra)


def calls(settings: Settings, facts: list[DocumentFacts], **configs: Any) -> int:
    configs.setdefault("reranker", False)
    nodes = configs.pop("only", None)
    graph = linear_graph(**configs)
    return pipeline_calls(settings, Project(corpus_config={}), graph, facts, nodes)


def test_a_local_pipeline_pays_only_for_its_answer() -> None:
    assert calls(PAID, [doc()]) == 1
    assert calls(FREE, [doc()]) == 0
    assert calls(PAID, [doc()], only={"source-1", "chunker-1"}) == 0


def test_contextual_chunking_is_counted_for_stale_documents_only() -> None:
    contextual = {"primary": "contextual", "chunk_size": 1000, "overlap": 0}
    stored = doc(chunked_as=frozenset({("contextual", 1000, 0)}), chunks=4)
    assert calls(PAID, [stored], chunker=contextual) == 1
    assert calls(PAID, [doc(), stored], chunker=contextual) == 4 + 1


def test_llm_reranker_and_augmentation_are_counted() -> None:
    plain = calls(PAID, [doc()])
    augmented = calls(PAID, [doc()], retriever={"augmentation": "hyde"})
    reranked = calls(PAID, [doc()], reranker={"primary": "llm_listwise"})
    assert augmented == plain + 1
    assert reranked > plain


def test_a_retriever_brings_the_candidates_of_its_reranker() -> None:
    for configs, depth in (
        ({"reranker": False}, 5),
        ({"reranker": {"top_n": 30}}, 30),
        ({"reranker": {"top_n": 30}, "retriever": {"top_k": 7}}, 7),
    ):
        graph = linear_graph(**configs)
        retriever = next(n for n in graph.nodes if isinstance(n, RetrieverNode))
        assert retrieval_depth(graph, retriever) == depth


def test_listed_documents_are_counted_with_the_projects_model_too() -> None:
    settings = Settings(llm_provider="fake", openai_api_key="sk-test")
    project = Project(corpus_config={"embedding_model": "text-embedding-3-small"})
    source = {"mode": "documents", "document_ids": [str(uuid.uuid4())]}
    listed = linear_graph(reranker=False, source=source)
    assert pipeline_calls(settings, project, listed, [doc()]) == 1
    assert pipeline_calls(settings, project, linear_graph(reranker=False), [doc()]) == 0
