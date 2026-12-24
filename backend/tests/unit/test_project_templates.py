"""Project templates agree with the recommender's base rules. covers: F-UI-08"""

from typing import get_args

from retrivex.chunking import ChunkConfig
from retrivex.config import Settings
from retrivex.recommend import vocabulary
from retrivex.recommend.suggest import BASE_RULES
from retrivex.schemas.projects import TemplateId
from retrivex.services.project_templates import TEMPLATES, chunking_for, corpus_config_for

VOCAB = vocabulary.build(Settings(_env_file=None, llm_provider="fake"))


def test_there_is_one_template_per_id() -> None:
    ids = [t.id for t in TEMPLATES]
    assert len(ids) == 6 and len(set(ids)) == 6
    assert set(ids) == set(get_args(TemplateId))


def test_each_chunking_is_its_base_rule_and_can_run() -> None:
    for template in TEMPLATES:
        config = chunking_for(template)
        if template.doc_type is None:
            assert template.id == "blank" and config is None
            continue
        rule = BASE_RULES[template.doc_type]
        assert config is not None
        assert (config.method, config.chunk_size, config.overlap) == (
            rule.method,
            rule.size,
            rule.overlap,
        )
        assert ChunkConfig.model_validate(config.model_dump(mode="json")) == config
        assert VOCAB.is_available("chunking", config.method), template.id


def test_the_values_are_those_of_the_plan() -> None:
    values = {
        t.id: (c.method, c.chunk_size, c.overlap) for t in TEMPLATES if (c := chunking_for(t))
    }
    assert values == {
        "legal": ("semantic", 500, 75),
        "code": ("code_aware", 650, 65),
        "academic": ("heading_based", 600, 90),
        "financial": ("semantic", 400, 100),
        "support": ("paragraph", 400, 50),
    }


def test_blank_stores_no_chunking_settings() -> None:
    assert corpus_config_for("blank") == {"template": "blank"}
    assert corpus_config_for("legal")["template"] == "legal"
