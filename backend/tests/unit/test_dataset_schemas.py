"""What the dataset requests refuse before it reaches the database.

covers: X-BEN-01, X-BEN-02
"""

from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from retrivex.schemas.datasets import DatasetCreate, DatasetUpdate, SynthesizeRequest


@pytest.mark.parametrize(
    ("model", "body", "field"),
    [
        (DatasetCreate, {"name": "a\x00b"}, "name"),
        (DatasetCreate, {"name": "a", "description": "\x00"}, "description"),
        (DatasetUpdate, {"name": "a\x00b"}, "name"),
        (DatasetUpdate, {"description": "d\x00"}, "description"),
        (SynthesizeRequest, {"name": "a\x00b"}, "name"),
    ],
)
def test_a_nul_character_is_refused_and_the_field_named(
    model: type[BaseModel], body: dict[str, Any], field: str
) -> None:
    with pytest.raises(ValidationError) as caught:
        model.model_validate(body)
    assert [e["loc"] for e in caught.value.errors()] == [(field,)]


@pytest.mark.parametrize("model", [DatasetCreate, DatasetUpdate])
def test_a_nul_character_in_an_item_is_refused(model: type[BaseModel]) -> None:
    item = {"id": "q1", "group": "g", "question": "a\x00b"}
    with pytest.raises(ValidationError) as caught:
        model.model_validate({"name": "x", "items": [item]})
    assert [e["loc"] for e in caught.value.errors()] == [("items", 0, "question")]
