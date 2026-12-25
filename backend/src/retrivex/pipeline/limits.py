"""Size caps of pipeline graphs and their free-form values (review A10-1).

A value is measured as compact UTF-8 JSON (the way JSONB prints numbers, so that a stored graph
is not larger than what was accepted). Measuring stops once the limit is passed and is not
recursive, so it is done before anything else walks the value.

Pure: no FastAPI or database imports.
"""

import json
import math
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from itertools import chain
from typing import Any

from pydantic import BaseModel

MAX_FREE_FORM_BYTES = 8 * 1024  # `filters.metadata` and a reranker's `parameters`
MAX_GRAPH_BYTES = 256 * 1024  # nodes, edges and settings together
MAX_BODY_BYTES = MAX_GRAPH_BYTES + 32 * 1024  # a request body: the graph and what is around it
_GRAPH_KEYS = ("nodes", "edges", "settings")
# More nodes than `/pipelines/validate` reads; a longer list is caught by the other limits.
_NODES_LOOKED_AT = 200
_NODE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


@dataclass(frozen=True)
class Oversize:
    field: str
    limit: int
    subject: str

    @property
    def message(self) -> str:
        return f"{self.subject} is larger than {self.limit} bytes as JSON"


def _scalar_size(value: Any, budget: int) -> int:
    if isinstance(value, str):
        if len(value) + 2 > budget:  # at least that much: not encoded to find out
            return len(value) + 2
        return len(json.dumps(value, ensure_ascii=False).encode("utf-8", "surrogatepass"))
    if value is None or value is True:
        return 4
    if value is False:
        return 5
    if isinstance(value, int):
        # an int too long to print has more digits than a quarter of its bits
        return value.bit_length() // 4 if value.bit_length() > 4096 else len(str(value))
    if isinstance(value, float):
        # JSONB writes 1e300 out in full
        return len(f"{Decimal(repr(value)):f}") if math.isfinite(value) else len(repr(value))
    return len(str(value)) + 2  # a UUID or the like


def json_size(value: Any, limit: int) -> int:
    """Bytes of `value` as compact JSON; some number above `limit` as soon as it passes it."""
    total = 0
    stack: list[Iterator[Any]] = [iter((value,))]
    while stack:
        for item in stack[-1]:
            if isinstance(item, BaseModel):
                item = item.model_dump(mode="json")
            if isinstance(item, dict):
                total += 2 + max(2 * len(item) - 1, 0)  # braces, colons and commas
                stack.append(chain.from_iterable(item.items()))
            elif isinstance(item, list | tuple):
                total += 2 + max(len(item) - 1, 0)
                stack.append(iter(item))
            else:
                total += _scalar_size(item, limit - total)
                if total <= limit:
                    continue
            break
        else:
            stack.pop()
        if total > limit:
            break
    return total


def _plain(value: Any) -> Any:
    return value.model_dump(mode="json") if isinstance(value, BaseModel) else value


def _get(value: Any, key: str) -> Any:
    value = _plain(value)
    return value.get(key) if isinstance(value, Mapping) else None


def free_form(value: Any, field: str, where: str = "") -> Oversize | None:
    """`value` (a `filters.metadata` or `parameters`) when it is too large."""
    if json_size(value, MAX_FREE_FORM_BYTES) <= MAX_FREE_FORM_BYTES:
        return None
    return Oversize(field, MAX_FREE_FORM_BYTES, f"{field}{where}")


def config_values(retriever: Any, reranker: Any, where: str = "") -> Oversize | None:
    """The free-form values of a retriever config and a reranker config."""
    return free_form(
        _get(_get(retriever, "filters"), "metadata"), "filters.metadata", where
    ) or free_form(_get(reranker, "parameters"), "parameters", where)


def oversize_graph(data: Mapping[str, Any]) -> Oversize | None:
    """What is too large in the `nodes`, `edges` and `settings` of `data` (those it has)."""
    nodes = data.get("nodes")
    if isinstance(nodes, list):
        for index, node in enumerate(nodes[:_NODES_LOOKED_AT]):
            node_id = _get(node, "id")
            # only a well-formed id is echoed
            named = isinstance(node_id, str) and _NODE_ID.fullmatch(node_id)
            where = f" of node '{node_id}'" if named else f" of node {index}"
            config = _get(node, "config")
            found = config_values(config, config, where)
            if found is not None:
                return found
    graph = {key: data[key] for key in _GRAPH_KEYS if key in data}
    if json_size(graph, MAX_GRAPH_BYTES) > MAX_GRAPH_BYTES:
        subject = "the graph (nodes, edges and settings)"
        return Oversize("graph", MAX_GRAPH_BYTES, subject)
    return None


def oversize_body(data: Mapping[str, Any]) -> Oversize | None:
    """What is too large in a request body that carries a graph, unknown keys included."""
    found = oversize_graph(data)
    if found is None and json_size(dict(data), MAX_BODY_BYTES) > MAX_BODY_BYTES:
        found = Oversize("body", MAX_BODY_BYTES, "the request body")
    return found
