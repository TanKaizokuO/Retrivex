"""Chunk quality: boundary, size and coherence per chunk and the mean.

covers: F-EVL-08
"""

import math

import pytest

from retrivex.config import Settings
from retrivex.evaluation import chunk_quality
from retrivex.evaluation.chunk_quality import boundary_score, coherence_from_embeddings, size_score
from retrivex.providers.embeddings.hash import HashEmbedder
from retrivex.providers.errors import ProviderError
from retrivex.schemas.evaluate import QualityRequest
from retrivex.services import evaluation_service


def test_boundary_score_rules() -> None:
    assert boundary_score("A full sentence.") == 1.0
    assert boundary_score("a lowercase start.") == 0.5
    assert boundary_score("Ends without a stop") == 0.5
    assert boundary_score("lowercase and no stop") == 0.0
    assert boundary_score('He said "yes"') == 1.0
    assert boundary_score("(See above)") == 1.0
    assert boundary_score("") == 0.0
    assert boundary_score("   ") == 0.0
    assert boundary_score("12 apples were eaten.") == 1.0  # no letter case to judge


def test_size_score_worked_examples() -> None:
    assert size_score(512, 512) == 1.0  # exactly the target
    assert size_score(1024, 512) == pytest.approx(math.exp(-1))  # twice the target, about 0.37
    assert size_score(256, 512) == pytest.approx(math.exp(-0.25))
    assert size_score(0, 512) == 0.0


def test_coherence_from_embeddings() -> None:
    assert coherence_from_embeddings([[1.0, 0.0]]) == 1.0  # one sentence or fewer
    assert coherence_from_embeddings([]) == 1.0
    assert coherence_from_embeddings([[1.0, 0.0], [1.0, 0.0]]) == pytest.approx(1.0)
    assert coherence_from_embeddings([[1.0, 0.0], [0.0, 1.0]]) == pytest.approx(0.0)
    assert coherence_from_embeddings([[1.0, 0.0], [-1.0, 0.0]]) == 0.0  # clamped from -1
    # pairs: (a,b)=1, (a,c)=0, (b,c)=0 -> mean 1/3
    assert coherence_from_embeddings([[1.0, 0], [1.0, 0], [0, 1.0]]) == pytest.approx(1 / 3)


async def test_score_chunks_with_hash_embedder() -> None:
    embedder = HashEmbedder("retrivex-hash-384", 384)
    text = "Pasta boils in salted water. Salted water boils pasta."
    scored = await chunk_quality.score_chunks([text, "tiny"], [len(text), 512], embedder)
    first, second = scored
    assert first.boundary.value == 1.0 and first.size.value == 1.0
    assert first.coherence.status == "ok" and first.coherence.value is not None
    assert first.overall == pytest.approx((1.0 + 1.0 + first.coherence.value) / 3, abs=1e-4)
    assert first.components == ["boundary", "coherence", "size"]
    assert second.boundary.value == 0.0  # lowercase start and no stop
    assert second.coherence.value == 1.0  # a single sentence


async def test_empty_chunk_scores_zero_boundary_and_skips_coherence() -> None:
    # F-EVL-08 acceptance 3
    (scored,) = await chunk_quality.score_chunks(
        [""], [512], HashEmbedder("retrivex-hash-384", 384)
    )
    assert scored.boundary.value == 0.0 and scored.size.value == 0.0
    assert scored.coherence.status == "skipped"
    assert scored.overall == 0.0 and scored.components == ["boundary", "size"]


async def test_without_an_embedder_coherence_is_skipped_and_overall_is_the_rest() -> None:
    (scored,) = await chunk_quality.score_chunks(["lowercase start."], [16], None)
    assert scored.coherence.status == "skipped"
    assert scored.overall == pytest.approx((0.5 + 1.0) / 2)


class DownEmbedder:
    provider = "down"
    model_id = "down-1"
    dim = 2
    max_tokens = 1
    batch_size = 1
    price_per_million_tokens = 0.0

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        raise ProviderError("embedder offline", provider="down")

    async def embed_query(self, text: str) -> list[float]:
        raise ProviderError("embedder offline", provider="down")


async def test_embedding_failure_is_an_error_not_a_score() -> None:
    scored = await chunk_quality.score_chunks(["One. Two."], [9], DownEmbedder())
    assert scored[0].coherence.status == "error" and scored[0].coherence.value is None
    assert "embedder offline" in (scored[0].coherence.reason or "")
    assert scored[0].overall is not None  # boundary and size still count


async def test_long_chunks_are_cut_to_the_sentence_cap_and_say_so() -> None:
    text = " ".join(f"Sentence number {i} here." for i in range(chunk_quality.MAX_SENTENCES + 20))
    (scored,) = await chunk_quality.score_chunks(
        [text], [512], HashEmbedder("retrivex-hash-384", 384)
    )
    assert scored.coherence.details["sentences"] == chunk_quality.MAX_SENTENCES
    assert scored.coherence.details["truncated_to_sentences"] == chunk_quality.MAX_SENTENCES


async def test_service_averages_and_counts() -> None:
    body = QualityRequest.model_validate(
        {
            "chunks": [
                {"text": "A complete chunk. It has two sentences.", "target_size": 39},
                {"text": "", "target_size": 512},
            ]
        }
    )
    out = await evaluation_service.run_chunk_quality(Settings(), body)
    assert [i.index for i in out.items] == [0, 1]
    assert out.average.boundary == 0.5  # (1.0 + 0.0) / 2
    assert out.coherence_counts.ok == 1 and out.coherence_counts.skipped == 1
    assert out.average.coherence == out.items[0].coherence.value
    assert out.embedding_provider == "retrivex"
    off = await evaluation_service.run_chunk_quality(
        Settings(),
        QualityRequest.model_validate({"chunks": [{"text": "Hi."}], "include_coherence": False}),
    )
    assert off.embedding_provider is None and off.average.coherence is None
