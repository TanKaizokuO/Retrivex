"""The response models of the JSON kept on a project match what writes it (P28a).

covers: X-CT-01
"""

from retrivex.analysis import profiler_llm
from retrivex.config import Settings
from retrivex.recommend import selector_llm, vocabulary
from retrivex.schemas.projects import AiSelectionOut, ContentProfileOut
from retrivex.services.recommend_service import describe_vocabulary


def settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def test_content_profile_has_every_profiler_field() -> None:
    assert set(ContentProfileOut.model_fields) == {
        *profiler_llm.ContentProfile.model_fields,
        "source",
        "analysis_history",
    }


async def test_a_selection_keeps_every_key() -> None:
    selection = await selector_llm.select_pipeline(
        None,
        vocabulary.build(settings(llm_provider="fake")),
        profile={},
        signals={"total_words": 900.0},
        metrics=None,
        doc_type="general",
        file_count=2,
        corpus_size="small",
        priority="accuracy",
        budget="moderate",
    )
    selection["corpus_fingerprint"] = "abc"
    assert AiSelectionOut.model_validate(selection).model_dump() == selection


def test_vocabulary_offers_no_model_to_name_without_a_real_llm() -> None:
    described = describe_vocabulary(settings(llm_provider="fake", llm_api_key="k"))
    assert described["llm"] == {"configured": False, "default_model": None, "models": []}


def test_vocabulary_lists_the_allowed_models_and_limits() -> None:
    described = describe_vocabulary(
        settings(
            llm_api_key="k",
            llm_model="a",
            allowed_llm_models=["b", "a"],
            max_upload_size_mb=7,
            zip_max_total_mb=8,
            zip_max_entries=9,
        )
    )
    assert described["llm"] == {"configured": True, "default_model": "a", "models": ["a", "b"]}
    assert described["limits"] == {
        "max_upload_mb": 7,
        "zip_max_total_mb": 8,
        "zip_max_entries": 9,
    }
    types = described["file_types"]
    assert types[".pdf"] == "pdf" and types[".zip"] == "zip" and ".doc" not in types
