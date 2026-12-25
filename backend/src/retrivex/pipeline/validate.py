"""Validate a pipeline graph: structure, then every node, then its cost. Nothing runs.

`parse_graph` reads nodes and edges loosely, so a bad node is a finding and not an exception;
`validate_graph` reports what can be known without a database. Project and document checks are the
caller's: it appends them to the report's `errors` and `warnings`.

An `Issue.field` is a dotted path inside the node's `config` for `invalid_config` and the node
checks, and inside the node for `invalid_node`; a settings finding starts with `settings`.
Messages never repeat a config value. Making no model call, this is safe to run for any request.

Pure: no FastAPI or database imports.
"""

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from pydantic import BaseModel, ValidationError

from retrivex.clip import MAX_LISTED_ERRORS
from retrivex.config import Settings
from retrivex.cost.estimate import Volume, pipeline_graph_cost
from retrivex.cost.pricing import CURRENCY, PRICES_AS_OF, PRICES_VERIFIED
from retrivex.errors import AppError
from retrivex.pipeline.schema import (
    INVALID,
    MAX_EDGES,
    MAX_NODES,
    NODE_ID_PATTERN,
    NODE_MODELS,
    UNSTORABLE,
    ChunkerNode,
    Edge,
    EmbedderNode,
    GeneratorNode,
    NodeBase,
    PipelineGraph,
    PipelineSettings,
    RerankerNode,
    RetrieverNode,
)
from retrivex.providers.allowlist import (
    check_embedding_model,
    check_llm_model,
    real_llm_configured,
)
from retrivex.providers.embeddings.catalogue import availability, canonical, find_spec
from retrivex.providers.errors import REASON_UNKNOWN_MODEL, ProviderUnavailable
from retrivex.providers.llm.base import get_llm
from retrivex.recommend.vocabulary import NODE_TYPES, Stage, Vocabulary
from retrivex.rerank import registry as rerank_registry
from retrivex.rerank.base import RerankerInvalid, RerankerUnavailable
from retrivex.retrieval.augment import AUGMENTED_STRATEGIES
from retrivex.retrieval.base import RetrievalError, RetrievalRequest
from retrivex.retrieval.ensemble import resolve_children

# Dimensions with an ANN index (D16); the database model's constant, which a test compares.
INDEXED_DIMENSIONS = (384, 768, 1024, 1536)


@dataclass(frozen=True)
class NodeRule:
    group: str
    min: int
    max: int | None  # None: no limit (branches)
    max_inputs: int


RULES: dict[str, NodeRule] = {
    "source": NodeRule("Source", 1, 1, 0),
    "chunker": NodeRule("Processing", 1, 1, 1),
    "embedder": NodeRule("Processing", 1, None, 1),
    "vector_store": NodeRule("Processing", 0, None, 1),
    "retriever": NodeRule("Retrieval", 1, None, 1),
    "reranker": NodeRule("Retrieval", 0, None, 1),
    "generator": NodeRule("Output", 1, None, 1),
}
ALLOWED_EDGES: tuple[tuple[str, str], ...] = (
    ("source", "chunker"),
    ("chunker", "embedder"),
    ("embedder", "vector_store"),
    ("embedder", "retriever"),
    ("vector_store", "retriever"),
    ("retriever", "reranker"),
    ("retriever", "generator"),
    ("reranker", "generator"),
)


def rules_dict() -> dict[str, Any]:
    """The `GET /pipelines/rules` body: the same for every user and environment."""
    return {
        "node_types": [
            {"type": name, "label": label, **asdict(RULES[name])} for name, label in NODE_TYPES
        ],
        "edges": [{"source": a, "target": b} for a, b in ALLOWED_EDGES],
        "limits": {"max_nodes": MAX_NODES, "max_edges": MAX_EDGES},
    }


@dataclass(frozen=True)
class Issue:
    code: str
    message: str
    node_id: str | None = None
    edge: dict[str, str | None] | None = None  # {source, target}
    field: str | None = None


@dataclass
class ValidationReport:
    errors: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)
    estimated_cost: dict[str, Any] = field(default_factory=dict)

    @property
    def valid(self) -> bool:
        return not self.errors

    @property
    def health(self) -> str:
        if self.errors:
            return "red"
        return "yellow" if self.warnings else "green"

    def error(
        self, code: str, message: str, node_id: str | None = None, field: str | None = None
    ) -> None:
        self.errors.append(Issue(code, message, node_id=node_id, field=field))

    def warning(
        self, code: str, message: str, node_id: str | None = None, field: str | None = None
    ) -> None:
        self.warnings.append(Issue(code, message, node_id=node_id, field=field))

    def listed(self) -> tuple[list[Issue], list[Issue]]:
        """The errors and warnings to send: at most `MAX_LISTED_ERRORS` of them, errors first,
        and one more that says how many are left out."""
        errors = self.errors[:MAX_LISTED_ERRORS]
        warnings = self.warnings[: MAX_LISTED_ERRORS - len(errors)]
        left_out = len(self.errors) + len(self.warnings) - len(errors) - len(warnings)
        if left_out:
            note = Issue("findings_left_out", f"{left_out} more findings are not listed")
            (errors if len(self.errors) > len(errors) else warnings).append(note)
        return errors, warnings

    def as_dict(self) -> dict[str, Any]:
        """`valid` and `health` are those of every finding; the lists are `listed()`."""
        errors, warnings = self.listed()
        return {
            "valid": self.valid,
            "health": self.health,
            "errors": [asdict(i) for i in errors],
            "warnings": [asdict(i) for i in warnings],
            "estimated_cost": self.estimated_cost,
        }


# --- loose parsing -----------------------------------------------------------------------------


def _safe_id(value: Any) -> str | None:
    """`value` when it is a well-formed node id, so it can be echoed in a finding."""
    return value if isinstance(value, str) and re.fullmatch(NODE_ID_PATTERN, value) else None


def _findings(exc: ValidationError) -> list[tuple[list[str], str]]:
    """(field path, message) per pydantic error; the input values are left out."""
    out: list[tuple[list[str], str]] = []
    for error in exc.errors(include_url=False, include_input=False):
        path = [str(part) for part in error["loc"]]
        if error["type"] in (INVALID, UNSTORABLE):
            extra = str(error.get("ctx", {}).get("field", ""))
            path += extra.split(".") if extra else []
        # pydantic's UUID message quotes a character of the input
        uuid_error = error["type"].startswith("uuid")
        out.append((path, "not a valid UUID" if uuid_error else error["msg"]))
    return out


def _dotted(path: list[str]) -> str | None:
    return ".".join(path)[:100] or None


def _node_issues(exc: ValidationError, node_id: str | None) -> list[Issue]:
    issues = []
    for path, message in _findings(exc):
        if path[:1] == ["config"]:
            where = _dotted(path[1:]) or "config"
            issues.append(Issue("invalid_config", message, node_id=node_id, field=where))
        else:
            issues.append(Issue("invalid_node", message, node_id=node_id, field=_dotted(path)))
    return issues


def _parse_node(index: int, raw: Any, issues: list[Issue]) -> NodeBase | None:
    """The node, or a stand-in with defaults for the invalid part so that the structure and the
    other fields are still checked; None when it cannot be placed at all."""
    if not isinstance(raw, dict):
        issues.append(Issue("invalid_node", f"node at position {index} is not an object"))
        return None
    node_id = _safe_id(raw.get("id"))
    kind = raw.get("type")
    if not isinstance(kind, str):
        issues.append(Issue("invalid_node", "a node needs a type", node_id=node_id, field="type"))
        return None
    model = NODE_MODELS.get(kind)
    if model is None:
        message = f"unknown node type {kind[:50]!r}"
        issues.append(Issue("unknown_node_type", message, node_id=node_id, field="type"))
        return None
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        issues.extend(_node_issues(exc, node_id))
    for keys in (("id", "type", "config"), ("id", "type")):
        try:
            return model.model_validate({key: raw[key] for key in keys if key in raw})
        except ValidationError:
            continue
    return None


def parse_graph(
    raw_nodes: Any, raw_edges: Any, raw_settings: Any = None
) -> tuple[PipelineGraph | None, list[Issue]]:
    """Read a graph loosely. The graph is None only when there is too much of it or a list is not
    a list. When issues are returned the graph is for checking only, not what was sent: unreadable
    nodes and edges are left out and an invalid config is replaced by the defaults."""
    if not isinstance(raw_nodes, list):
        return None, [Issue("invalid_node", "nodes must be a list")]
    if not isinstance(raw_edges, list):
        return None, [Issue("invalid_edge", "edges must be a list")]
    if len(raw_nodes) > MAX_NODES or len(raw_edges) > MAX_EDGES:
        message = f"a pipeline has at most {MAX_NODES} nodes and {MAX_EDGES} edges"
        return None, [Issue("too_large", message)]

    issues: list[Issue] = []
    nodes: dict[str, NodeBase] = {}
    left_out: set[str] = set()
    for index, raw in enumerate(raw_nodes):
        node = _parse_node(index, raw, issues)
        if node is None:
            node_id = _safe_id(raw.get("id")) if isinstance(raw, dict) else None
            if node_id is not None:
                left_out.add(node_id)
        elif node.id in nodes:
            issues.append(
                Issue("duplicate_node_id", "another node has this id", node_id=node.id, field="id")
            )
        else:
            nodes[node.id] = node

    edges: list[Edge] = []
    for raw in raw_edges:
        try:
            edge = Edge.model_validate(raw)
        except ValidationError as exc:
            ends = (
                {key: _safe_id(raw.get(key)) for key in ("source", "target")}
                if isinstance(raw, dict)
                else None
            )
            issues.extend(
                Issue("invalid_edge", message, edge=ends, field=_dotted(path))
                for path, message in _findings(exc)
            )
            continue
        missing = [end for end in (edge.source, edge.target) if end not in nodes]
        if not missing:
            edges.append(edge)
        elif any(end not in left_out for end in missing):  # a left-out node is already reported
            ends = {"source": edge.source, "target": edge.target}
            message = "an edge points at a node that does not exist"
            issues.append(Issue("unknown_edge_endpoint", message, edge=ends))

    settings = PipelineSettings()
    if raw_settings is not None:
        try:
            settings = PipelineSettings.model_validate(raw_settings)
        except ValidationError as exc:
            issues.extend(
                Issue("invalid_config", message, field=_dotted(["settings", *path]))
                for path, message in _findings(exc)
            )
    graph = PipelineGraph.model_validate(
        {"nodes": list(nodes.values()), "edges": edges, "settings": settings}
    )
    return graph, issues


# --- structure ---------------------------------------------------------------------------------


def _reach(start: list[str], follow: Mapping[str, list[str]]) -> set[str]:
    seen = set(start)
    stack = list(start)
    while stack:
        for nxt in follow[stack.pop()]:
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return seen


def _cycle_nodes(ids: list[str], pairs: list[tuple[str, str]]) -> list[str]:
    """One node on each cycle: Kahn's algorithm, breaking a cycle it stops at until none is left."""
    edges = set(pairs)
    found: list[str] = []
    while True:
        indegree = Counter(target for _, target in edges)
        ready = [i for i in ids if not indegree[i]]
        done: set[str] = set()
        while ready:
            node = ready.pop()
            done.add(node)
            for source, target in edges:
                if source == node:
                    indegree[target] -= 1
                    if not indegree[target]:
                        ready.append(target)
        left = [i for i in ids if i not in done]
        if not left:
            return found
        # Every node left has a predecessor that is left: walking back must repeat a node.
        node, walked = left[0], set[str]()
        while node not in walked:
            walked.add(node)
            node = next(s for s, t in sorted(edges) if t == node and s not in done)
        found.append(node)
        edges = {(s, t) for s, t in edges if t != node}


def _check_structure(graph: PipelineGraph, report: ValidationReport) -> None:
    types: dict[str, str] = {node.id: node.type for node in graph.nodes}
    counts = Counter(types.values())
    for name, rule in RULES.items():
        if counts[name] < rule.min:
            report.error("missing_node", f"the pipeline needs a {name} node")
        if rule.max is not None and counts[name] > rule.max:
            extras = [i for i, kind in types.items() if kind == name][rule.max :]
            for node_id in extras:
                report.error(
                    "too_many_nodes_of_type",
                    f"only {rule.max} {name} node is allowed",
                    node_id=node_id,
                )

    children: dict[str, list[str]] = {i: [] for i in types}
    parents: dict[str, list[str]] = {i: [] for i in types}
    for edge in graph.edges:
        ends: dict[str, str | None] = {"source": edge.source, "target": edge.target}
        if edge.target in children[edge.source]:
            report.errors.append(Issue("duplicate_edge", "these nodes are joined twice", edge=ends))
            continue
        children[edge.source].append(edge.target)
        parents[edge.target].append(edge.source)
        pair = (types[edge.source], types[edge.target])
        if edge.source != edge.target and pair not in ALLOWED_EDGES:  # a self loop is a cycle
            message = f"a {pair[0]} cannot feed a {pair[1]}"
            report.errors.append(Issue("edge_not_allowed", message, edge=ends))

    for node_id, incoming in parents.items():
        allowed = RULES[types[node_id]].max_inputs
        if len(incoming) > max(allowed, 1):
            report.error("too_many_inputs", "a node takes one input", node_id=node_id)

    pairs = [(source, target) for source, targets in children.items() for target in targets]
    for node_id in _cycle_nodes(list(types), pairs):
        report.error("cycle", "the connections through this node form a cycle", node_id=node_id)

    sources = [i for i, kind in types.items() if kind == "source"]
    generators = [i for i, kind in types.items() if kind == "generator"]
    reached = _reach(sources, children) if sources else set(types)
    reaches = _reach(generators, parents) if generators else set(types)
    for node_id in types:
        if node_id not in reached:
            report.error("unreachable", "nothing connects the source to this node", node_id=node_id)
        elif node_id not in reaches:
            report.error(
                "no_path_to_generator", "this node does not lead to a generator", node_id=node_id
            )


def structure_errors(graph: PipelineGraph) -> list[Issue]:
    """The structural errors of `graph` alone: no settings, no database."""
    report = ValidationReport()
    _check_structure(graph, report)
    return report.errors


# --- node checks -------------------------------------------------------------------------------


def _llm_problem(settings: Settings) -> str | None:
    try:
        get_llm(settings)
    except ProviderUnavailable as exc:
        return exc.message
    return None


def _check_technique(
    report: ValidationReport,
    vocab: Vocabulary,
    stage: Stage,
    technique_id: str,
    node_id: str,
    where: str,
    *,
    runs: bool = True,
) -> bool:
    """Whether the id is a registry id and, when it `runs`, available."""
    found = vocab.get(stage, technique_id)
    if found is None:
        message = f"not a known {stage} technique"
    elif found.id != technique_id:
        message = f"this is an alias: use '{found.id}'"
    elif found.origin != "registry":
        message = f"'{found.id}' is a recommender technique, not a registry id"
        if found.executes_as is not None:
            message += f": it runs as '{found.executes_as}'"
    elif runs and not found.available:
        message = f"'{found.id}' cannot run here: {found.reason}"
        report.error("technique_unavailable", message, node_id=node_id, field=where)
        return False
    else:
        return True
    report.error("unknown_technique", message, node_id=node_id, field=where)
    return False


def _check_alternatives(
    report: ValidationReport,
    vocab: Vocabulary,
    stage: Stage,
    node: ChunkerNode | RetrieverNode | RerankerNode,
) -> None:
    for index, row in enumerate(node.config.techniques):
        if row.id == node.config.primary:
            continue
        where = f"techniques.{index}"
        if (
            _check_technique(report, vocab, stage, row.id, node.id, f"{where}.id", runs=False)
            and row.enabled
        ):
            report.warning(
                "technique_not_run",
                f"'{row.id}' is saved but does not run: only the primary technique does",
                node_id=node.id,
                field=where,
            )


def _check_chunker(report: ValidationReport, vocab: Vocabulary, node: ChunkerNode) -> None:
    config = node.config
    _check_technique(report, vocab, "chunking", config.primary, node.id, "primary")
    _check_alternatives(report, vocab, "chunking", node)
    if config.primary != "contextual":
        return
    if config.base_method == "contextual":
        message = "contextual cannot be its own base method"
        report.error("invalid_parameters", message, node_id=node.id, field="base_method")
    else:
        _check_technique(report, vocab, "chunking", config.base_method, node.id, "base_method")


def _check_embedder(
    report: ValidationReport, vocab: Vocabulary, settings: Settings, node: EmbedderNode
) -> None:
    model_id = canonical(node.config.model or settings.default_embedding_model)
    spec = find_spec(model_id)
    if spec is None:
        known = vocab.get("embedding", model_id)
        if known is None:
            code, message = "unknown_model", "not a known embedding model"
        else:
            code, message = "model_unavailable", f"cannot run here: {known.reason}"
        report.error(code, message, node_id=node.id, field="model")
        return
    ok, reason = availability(spec, settings)
    if not ok:
        message = f"'{spec.id}' cannot run here: {reason}"
        report.error("model_unavailable", message, node_id=node.id, field="model")
        return
    try:
        check_embedding_model(settings, spec.id)
    except AppError:
        message = f"'{spec.id}' is not enabled on this server"
        report.error("model_not_allowed", message, node_id=node.id, field="model")
        return
    if spec.dimensions not in INDEXED_DIMENSIONS:
        message = f"'{spec.id}' has no vector index: every search scans all chunks"
        report.warning("exact_scan", message, node_id=node.id, field="model")


def _check_retriever(
    report: ValidationReport, vocab: Vocabulary, settings: Settings, node: RetrieverNode
) -> None:
    config = node.config
    _check_technique(report, vocab, "retrieval", config.primary, node.id, "primary")
    _check_alternatives(report, vocab, "retrieval", node)
    if config.augmentation is not None:
        implied = AUGMENTED_STRATEGIES.get(config.primary)
        if implied is not None and implied != config.augmentation:
            message = f"'{config.primary}' already applies '{implied}'"
            report.error("invalid_parameters", message, node_id=node.id, field="augmentation")
        problem = _llm_problem(settings)
        if problem is not None:
            report.error("model_unavailable", problem, node_id=node.id, field="augmentation")

    if config.children is None:
        return
    runs = config.primary == "ensemble"
    checked = [
        _check_technique(report, vocab, "retrieval", child, node.id, f"children.{index}", runs=runs)
        for index, child in enumerate(config.children)
    ]
    if runs and all(checked):
        try:
            resolve_children(RetrievalRequest(query="", children=tuple(config.children)))
        except RetrievalError:
            message = "these strategies cannot be combined: an ensemble child cannot be the "
            message += "ensemble or need a language model"
            report.error("invalid_parameters", message, node_id=node.id, field="children")


def _check_reranker(
    report: ValidationReport, vocab: Vocabulary, settings: Settings, node: RerankerNode
) -> None:
    config = node.config
    runs = _check_technique(report, vocab, "reranking", config.primary, node.id, "primary")
    _check_alternatives(report, vocab, "reranking", node)
    if not runs:
        return
    try:  # builds the reranker without calling a model
        rerank_registry.build(
            config.primary,
            config.model,
            config.parameters,
            rerank_registry.BuildContext(settings=settings),
        )
    except RerankerInvalid:
        where = "parameters" if config.parameters else "model"
        message = f"the model or parameters are not valid for '{config.primary}'"
        report.error("invalid_parameters", message, node_id=node.id, field=where)
    except RerankerUnavailable as exc:
        report.error("technique_unavailable", exc.message, node_id=node.id, field="primary")
    except ProviderUnavailable as exc:  # before AppError, its base class
        unknown = exc.reason == REASON_UNKNOWN_MODEL
        report.error(
            "unknown_model" if unknown else "model_unavailable",
            "a model this reranker needs cannot be used",
            node_id=node.id,
            field="parameters" if config.parameters else "primary",
        )
    except AppError:
        message = "a model this reranker names is not enabled on this server"
        report.error("model_not_allowed", message, node_id=node.id, field="model")


def _check_generator(report: ValidationReport, settings: Settings, node: GeneratorNode) -> None:
    problem = _llm_problem(settings)
    if problem is not None:
        report.error("model_unavailable", problem, node_id=node.id, field="model")
        return
    try:
        check_llm_model(settings, node.config.model)
    except AppError:
        message = "this language model is not enabled on this server"
        report.error("model_not_allowed", message, node_id=node.id, field="model")


def _check_nodes(
    graph: PipelineGraph, vocab: Vocabulary, settings: Settings, report: ValidationReport
) -> None:
    for node in graph.nodes:
        if isinstance(node, ChunkerNode):
            _check_chunker(report, vocab, node)
        elif isinstance(node, EmbedderNode):
            _check_embedder(report, vocab, settings, node)
        elif isinstance(node, RetrieverNode):
            _check_retriever(report, vocab, settings, node)
        elif isinstance(node, RerankerNode):
            _check_reranker(report, vocab, settings, node)
        elif isinstance(node, GeneratorNode):
            _check_generator(report, settings, node)


# --- cost --------------------------------------------------------------------------------------


def _utility_model(settings: Settings) -> str:
    """What writes contexts and augmentations in a run on this server (`fake` costs nothing)."""
    return settings.llm_model if real_llm_configured(settings) else "fake"


def cost_view(graph: PipelineGraph, settings: Settings) -> dict[str, Any]:
    """The graph as `pipeline_graph_cost` reads it: the chunker and the first embedder, retriever
    and generator, with the reranker that retriever feeds.

    The node configs are passed as they are, so that function alone decides what they cost; only
    what depends on the server (the models a config leaves unset) is filled in here.
    """
    chunker = next((n for n in graph.nodes if isinstance(n, ChunkerNode)), None)
    embedder = next((n for n in graph.nodes if isinstance(n, EmbedderNode)), None)
    retriever = next((n for n in graph.nodes if isinstance(n, RetrieverNode)), None)
    generator = next((n for n in graph.nodes if isinstance(n, GeneratorNode)), None)
    fed = {e.target for e in graph.edges if retriever is not None and e.source == retriever.id}
    reranker = next((n for n in graph.nodes if isinstance(n, RerankerNode) and n.id in fed), None)

    nodes: list[dict[str, Any]] = []

    def add(node: NodeBase, kind: str, config: dict[str, Any]) -> None:
        nodes.append({"id": node.id, "type": kind, "config": config})

    def dump(config: BaseModel) -> dict[str, Any]:
        return config.model_dump(mode="json", exclude_none=True, exclude={"techniques"})

    if chunker is not None:
        add(chunker, "chunker", dump(chunker.config))
    if embedder is not None:
        model = embedder.config.model or settings.default_embedding_model
        add(embedder, "embedder", {"model": canonical(model)})
    if retriever is not None:
        add(retriever, "retriever", dump(retriever.config))
    if reranker is not None:
        add(reranker, "reranker", dump(reranker.config))
    if generator is not None:
        model = generator.config.model or _utility_model(settings)
        add(generator, "generator", {**dump(generator.config), "model": model})
    return {"nodes": nodes}


def _estimate(
    graph: PipelineGraph | None, settings: Settings, volume: Volume, report: ValidationReport
) -> dict[str, Any]:
    """The `estimated_cost` body. An unpriced graph has null amounts, never zero."""
    out: dict[str, Any] = {
        "status": "unpriced",
        "currency": CURRENCY,
        "ingestion": None,
        "per_query": None,
        "monthly_queries": None,
        "total": None,
        "queries_per_month": volume.queries_per_month,
        "doc_char_count": volume.doc_char_count,
        "prices_as_of": PRICES_AS_OF,
        "prices_verified": PRICES_VERIFIED,
        "notes": [],
        "per_query_breakdown": None,
        "ingestion_breakdown": None,
    }
    if graph is None:
        return out
    cost = pipeline_graph_cost(
        cost_view(graph, settings),
        volume,
        utility_model=_utility_model(settings),
        max_doc_chars=settings.contextual_max_doc_chars,
        default_embedding_model=canonical(settings.default_embedding_model),
    )
    notes = list(cost.notes)
    counts = Counter(node.type for node in graph.nodes)
    if any(counts[kind] > 1 for kind in ("embedder", "retriever", "generator")):
        notes.append("several embedders, retrievers or generators: the first of each is priced")
    out["notes"] = notes
    for error in cost.errors:
        if error["code"] != "NO_EMBEDDER":  # a missing node is already an error
            technique = error["code"] == "UNKNOWN_TECHNIQUE"
            what = "technique" if technique else "model"
            message = f"there is no price for this {what}, so the cost is unknown"
            field = "primary" if technique else "model"
            report.warning("cost_unpriced", message, node_id=error["node_id"], field=field)
    if cost.status == "ok" and cost.ingestion is not None and cost.query is not None:
        out.update(
            status="ok",
            ingestion=cost.ingestion.total_ingestion_cost,
            per_query=cost.query.per_query_cost,
            monthly_queries=cost.monthly_query_cost,
            total=cost.estimated_cost,
            per_query_breakdown=dict(cost.query.breakdown),
            ingestion_breakdown={
                "embedding": cost.ingestion.embedding_cost,
                "contextual_chunking": cost.ingestion.contextual_chunking_cost,
            },
        )
    return out


def validate_graph(
    graph: PipelineGraph | None,
    vocab: Vocabulary,
    settings: Settings,
    volume: Volume,
    parse_issues: Sequence[Issue] = (),
) -> ValidationReport:
    """The report for a parsed graph: `parse_issues` (from `parse_graph`), then the structure,
    then every node (also when the structure is broken), then the cost. `graph` None reports the
    parse issues alone."""
    report = ValidationReport(errors=list(parse_issues))
    if graph is not None:
        _check_structure(graph, report)
        _check_nodes(graph, vocab, settings, report)
    report.estimated_cost = _estimate(graph, settings, volume, report)
    return report
