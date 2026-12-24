"""Project templates: a starting chunking choice for a new project (F-UI-08).

The numbers are the rows of the recommender's `BASE_RULES`, read from it, so a template and a
recommendation for the same kind of document agree.
"""

from dataclasses import dataclass

from retrivex.chunking import ChunkConfig
from retrivex.recommend.suggest import BASE_RULES
from retrivex.schemas.projects import TemplateId


@dataclass(frozen=True, slots=True)
class ProjectTemplate:
    id: TemplateId
    name: str
    description: str
    doc_type: str | None  # a row of BASE_RULES; None stores no chunking settings


TEMPLATES: tuple[ProjectTemplate, ...] = (
    ProjectTemplate("legal", "Legal Q&A", "Contracts and policies", "legal"),
    ProjectTemplate("code", "Codebase search", "Source files", "code"),
    ProjectTemplate("academic", "Academic research", "Papers with sections", "academic"),
    ProjectTemplate("financial", "Financial analysis", "Reports with tables", "financial"),
    ProjectTemplate("support", "Customer support", "FAQs and tickets", "support"),
    ProjectTemplate("blank", "Start blank", "Choose settings later", None),
)


def chunking_for(template: ProjectTemplate) -> ChunkConfig | None:
    if template.doc_type is None:
        return None
    rule = BASE_RULES[template.doc_type]
    return ChunkConfig(method=rule.method, chunk_size=rule.size, overlap=rule.overlap)


def corpus_config_for(template_id: TemplateId) -> dict[str, object]:
    """What a new project stores in `corpus_config`."""
    template = next(t for t in TEMPLATES if t.id == template_id)
    stored: dict[str, object] = {"template": template.id}
    config = chunking_for(template)
    if config is not None:
        stored["chunking"] = config.model_dump(mode="json")
    return stored
