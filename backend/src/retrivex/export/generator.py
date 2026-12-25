"""A pipeline graph as a runnable project: `flatten` the graph, then `generate` the files.

Every value of the pipeline goes into `pipeline.json` and nowhere else: the templates receive
server-side constants only (which parts the app needs, pinned requirements), so nothing a user
typed can become code, YAML or a variable. File paths are the fixed manifest below and the
vendored module names.

Pure: no settings, no database, no secrets. Making no model call, this is safe to run for any
request.
"""

import io
import json
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from importlib import metadata
from typing import Any, Literal

from jinja2 import Environment, PackageLoader, StrictUndefined
from pydantic import BaseModel, ConfigDict, ValidationError

from retrivex.chunking.registry import UnknownChunkingMethod, get_spec
from retrivex.export.vendor import vendored_files
from retrivex.pipeline.schema import (
    ChunkerNode,
    EmbedderNode,
    GeneratorNode,
    NodeBase,
    PipelineGraph,
    RerankerNode,
    RetrieverNode,
    retrieval_depth,
)
from retrivex.pipeline.validate import structure_errors
from retrivex.providers.embeddings.catalogue import canonical, find_spec
from retrivex.rerank import registry as rerank_registry
from retrivex.rerank.base import RerankerInvalid
from retrivex.rerank.cross_encoder import KNOWN_MODELS
from retrivex.retrieval import registry as retrieval_registry
from retrivex.retrieval.augment import AUGMENTED_STRATEGIES
from retrivex.retrieval.base import RetrievalError, RetrievalRequest
from retrivex.retrieval.ensemble import resolve_children

PINNED = (
    "numpy",
    "pydantic",
    "httpx",
    "anyio",
    "typer",
    "fastapi",
    "uvicorn",
    "python-multipart",
    "pdfplumber",
    "python-docx",
)
LOCAL_REQUIREMENT = "sentence-transformers>=5,<7"

CONFIG_FILE = "pipeline.json"
# Path in the export -> template. With `pipeline.json` and `ragcore/` this is every file.
TEMPLATES: dict[str, str] = {
    "app.py": "app.py.j2",
    "providers.py": "providers.py.j2",
    "store.py": "store.py.j2",
    "requirements.txt": "requirements.txt.j2",
    "Dockerfile": "Dockerfile.j2",
    "compose.yaml": "compose.yaml.j2",
    ".env.example": "env.example.j2",
    "README.md": "README.md.j2",
}
DOCKER_FILES = ("Dockerfile", "compose.yaml", ".env.example")
ZIP_NAME = "rag-pipeline.zip"

_LLM_RERANKERS = ("llm_pointwise", "llm_listwise")
_CROSS_ENCODERS = ("cross_encoder", "bge")


class ExportError(ValueError):
    """A pipeline that cannot be exported. `code` is stable; messages repeat no config value."""

    def __init__(self, code: str, message: str, node_id: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.node_id = node_id


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EmbedderSettings(_Strict):
    model: str
    dim: int


class RetrieverSettings(_Strict):
    method: str
    top_k: int
    alpha: float
    mmr_lambda: float
    fetch_k: int
    augmentation: Literal["multi_query", "hyde", "expansion"] | None
    variants: int
    children: list[str] | None
    window: int
    parent_size: int
    rrf_k: int
    filters: dict[str, Any] | None


class RerankerSettings(_Strict):
    method: str
    model: str | None
    parameters: dict[str, Any]
    top_n: int
    top_k: int


class GeneratorSettings(_Strict):
    model: str | None
    system_prompt: str | None
    temperature: float
    max_tokens: int
    context_chunks: int
    context_chars: int


class ExportConfig(_Strict):
    """The content of `pipeline.json`: primary techniques only, no ids, names or server settings."""

    format: Literal[1] = 1
    chunker: dict[str, Any]
    embedder: EmbedderSettings
    retriever: RetrieverSettings
    reranker: RerankerSettings | None
    generator: GeneratorSettings


@dataclass(frozen=True)
class Needs:
    """Which optional parts an app with this config uses."""

    hosted: bool  # an OpenAI or Cohere embedder
    cohere: bool
    local_embedder: bool
    cross_encoder: bool
    reranker: bool

    @property
    def torch(self) -> bool:
        return self.local_embedder or self.cross_encoder


# --- flatten ------------------------------------------------------------------------------------


def _only[N: NodeBase](graph: PipelineGraph, kind: type[N]) -> N | None:
    found = [node for node in graph.nodes if isinstance(node, kind)]
    if len(found) > 1:
        raise ExportError(
            "branched",
            "only a pipeline with one path can be exported: remove the extra branch",
            found[1].id,
        )
    return found[0] if found else None


def _required[N: NodeBase](graph: PipelineGraph, kind: type[N]) -> N:
    node = _only(graph, kind)
    if node is None:  # `structure_errors` reports it first
        raise ExportError("missing_node", "the pipeline is incomplete")
    return node


def _chunker(node: ChunkerNode) -> dict[str, Any]:
    try:
        config = node.config.to_chunk_config()
        methods = [config.method]
        if config.method == "contextual":
            if config.base_method == "contextual":
                raise ExportError(
                    "invalid_parameters", "contextual cannot be its own base method", node.id
                )
            methods.append(config.base_method)
        available = all(get_spec(method).fn is not None for method in methods)
    except ValidationError:
        raise ExportError("invalid_config", "the chunker settings are not valid", node.id) from None
    except UnknownChunkingMethod:
        raise ExportError("unknown_technique", "not a known chunking method", node.id) from None
    if not available:
        raise ExportError("technique_unavailable", "this chunking method cannot run", node.id)
    return config.model_dump(mode="json")


def _embedding_model(model: str, node_id: str) -> str:
    spec = find_spec(canonical(model))
    if spec is None:
        raise ExportError("unknown_model", "this embedding model cannot be exported", node_id)
    return spec.id


def _retriever(graph: PipelineGraph, node: RetrieverNode) -> RetrieverSettings:
    config = node.config
    try:
        method = retrieval_registry.get_info(config.primary).name
        retrieval_registry.get_strategy(method)
        if method == "ensemble":
            resolve_children(RetrievalRequest(query="", children=tuple(config.children or ())))
    except RetrievalError:
        message = "this retrieval strategy or one of its children cannot run"
        raise ExportError("technique_unavailable", message, node.id) from None
    implied = AUGMENTED_STRATEGIES.get(method)
    if implied is not None and config.augmentation not in (None, implied):
        raise ExportError(
            "invalid_parameters", "the strategy already applies another augmentation", node.id
        )
    filters = config.filters.model_dump(mode="json") if config.filters else None
    return RetrieverSettings(
        method=method,
        top_k=retrieval_depth(graph, node),
        alpha=config.alpha,
        mmr_lambda=config.mmr_lambda,
        fetch_k=config.fetch_k,
        augmentation=config.augmentation,
        variants=config.variants,
        children=list(config.children) if config.children else None,
        window=config.window,
        parent_size=config.parent_size,
        rrf_k=config.rrf_k,
        filters=filters,
    )


@dataclass(frozen=True)
class _Specs:
    """Turns the nested reranker parameters into explicit specs with every default filled in, by
    the rules of `rerank.registry.build`, without building anything."""

    default_embedding_model: str
    node_id: str

    def _invalid(self) -> ExportError:
        return ExportError(
            "invalid_parameters", "the reranker model or parameters are not valid", self.node_id
        )

    def spec(
        self, method: str, model: str | None, parameters: dict[str, Any], depth: int = 0
    ) -> dict[str, Any]:
        if depth > rerank_registry.MAX_DEPTH:
            raise self._invalid()
        try:
            info = rerank_registry.get_info(method)
            params = info.params.model_validate(parameters)
        except (RerankerInvalid, ValidationError):
            raise self._invalid() from None
        name = info.name
        if info.deferred is not None:
            raise ExportError("technique_unavailable", "this reranker is not built", self.node_id)
        if model is not None and name not in (*_LLM_RERANKERS, *_CROSS_ENCODERS):
            raise self._invalid()
        if name in _CROSS_ENCODERS and model is not None and model not in KNOWN_MODELS:
            raise self._invalid()
        data = params.model_dump(mode="json")
        if isinstance(params, rerank_registry.ListwiseParams):
            if params.step_size > params.window_size:
                raise self._invalid()
        elif isinstance(params, rerank_registry.DiversityParams):
            if not 0.0 <= params.lambda_param <= 1.0:
                raise self._invalid()
            wanted = params.embedding_model or self.default_embedding_model
            data["embedding_model"] = _embedding_model(wanted, self.node_id)
        elif isinstance(params, rerank_registry.LostInMiddleParams):
            pre = params.pre_reranker
            if pre is not None:
                data["pre_reranker"] = self.spec(pre.method, pre.model, pre.parameters, depth + 1)
        elif isinstance(params, rerank_registry.ContextualParams):
            default = rerank_registry.NestedSpec(method=rerank_registry.DEFAULT_METHOD)
            base = params.base or default
            data["base"] = self.spec(base.method, base.model, base.parameters, depth + 1)
        elif isinstance(params, rerank_registry.CascadeParams):
            stages = params.stages or [
                rerank_registry.StageParams.model_validate(stage)
                for stage in rerank_registry.DEFAULT_CASCADE
            ]
            data["stages"] = []
            for stage in stages:
                if rerank_registry.normalize(stage.method) == "cascade":
                    raise self._invalid()
                inner = self.spec(stage.method, stage.model, stage.parameters, depth + 1)
                data["stages"].append({**inner, "keep": stage.keep})
        return {"method": name, "model": model, "parameters": data}


def flatten(graph: PipelineGraph, default_embedding_model: str) -> ExportConfig:
    """The one path of `graph` as a config. `default_embedding_model` is what the server uses for
    a node that names none. Raises `ExportError`."""
    errors = structure_errors(graph)
    if errors:
        first = errors[0]
        raise ExportError(first.code, first.message, first.node_id)
    chunker = _required(graph, ChunkerNode)
    embedder = _required(graph, EmbedderNode)
    retriever = _required(graph, RetrieverNode)
    generator = _required(graph, GeneratorNode)
    reranker = _only(graph, RerankerNode)

    chunker_settings = _chunker(chunker)
    model = _embedding_model(embedder.config.model or default_embedding_model, embedder.id)
    spec = find_spec(model)
    assert spec is not None
    reranker_settings = None
    if reranker is not None:
        config = reranker.config
        specs = _Specs(default_embedding_model, reranker.id)
        reranker_settings = RerankerSettings(
            **specs.spec(config.primary, config.model, config.parameters),
            top_n=config.top_n,
            top_k=config.top_k,
        )
    g = generator.config
    return ExportConfig(
        chunker=chunker_settings,
        embedder=EmbedderSettings(model=model, dim=spec.dimensions),
        retriever=_retriever(graph, retriever),
        reranker=reranker_settings,
        generator=GeneratorSettings(
            model=g.model,
            system_prompt=g.system_prompt,
            temperature=g.temperature,
            max_tokens=g.max_tokens,
            context_chunks=g.context_chunks,
            context_chars=g.context_chars,
        ),
    )


# --- generate -----------------------------------------------------------------------------------


def _reranker_specs(spec: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """`spec` and every spec nested in it."""
    yield spec
    params = spec["parameters"]
    nested = [params.get("pre_reranker"), params.get("base"), *params.get("stages", [])]
    for inner in nested:
        if inner:
            yield from _reranker_specs(inner)


def needs_of(config: ExportConfig) -> Needs:
    specs: list[dict[str, Any]] = []
    if config.reranker is not None:
        specs = list(_reranker_specs(config.reranker.model_dump(mode="json")))
    models = [config.embedder.model]
    models += [s["parameters"]["embedding_model"] for s in specs if s["method"] == "diversity"]
    providers = {spec.provider for model in models if (spec := find_spec(model)) is not None}
    return Needs(
        hosted=bool(providers & {"openai", "cohere"}),
        cohere="cohere" in providers,
        local_embedder="local" in providers,
        cross_encoder=any(s["method"] in _CROSS_ENCODERS for s in specs),
        reranker=config.reranker is not None,
    )


def uses_keywords(retriever: RetrieverSettings) -> bool:
    """Whether passages are ranked by keywords: by BM25 in the app, by PostgreSQL on the server."""
    method = "hybrid" if retriever.method in AUGMENTED_STRATEGIES else retriever.method
    names: tuple[str, ...] = (method,)
    if method == "ensemble":
        children = tuple(retriever.children or ())
        names = resolve_children(RetrievalRequest(query="", children=children))
    weighted = retriever.alpha < 1  # at 1 the hybrid ones search vectors only
    return any(n == "keyword" or (weighted and n in ("hybrid", "metadata_filter")) for n in names)


def requirements(needs: Needs) -> list[str]:
    """Pinned to what this server runs, so the app gets the versions the code was tested with."""
    lines = [f"{name}=={metadata.version(name)}" for name in PINNED]
    return [*lines, LOCAL_REQUIREMENT] if needs.torch else lines


def _environment() -> Environment:
    # Not HTML: nothing to escape, and no user value reaches a template.
    return Environment(
        loader=PackageLoader("retrivex.export"),
        undefined=StrictUndefined,
        autoescape=False,
        keep_trailing_newline=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )


def config_json(config: ExportConfig) -> str:
    data = config.model_dump(mode="json")
    return json.dumps(data, ensure_ascii=True, allow_nan=False, indent=2, sort_keys=True) + "\n"


def generate(config: ExportConfig) -> dict[str, str]:
    """Path -> content of the whole project."""
    needs = needs_of(config)
    constants = {
        "needs_hosted": needs.hosted,
        "needs_cohere": needs.cohere,
        "needs_local": needs.local_embedder,
        "needs_torch": needs.torch,
        "has_reranker": needs.reranker,
        "uses_keywords": uses_keywords(config.retriever),
        "requirements": requirements(needs),
    }
    environment = _environment()
    files = {
        path: environment.get_template(template).render(constants)
        for path, template in TEMPLATES.items()
    }
    files[CONFIG_FILE] = config_json(config)
    files.update(
        vendored_files(hosted=needs.hosted, local=needs.local_embedder, rerank=needs.reranker)
    )
    return dict(sorted(files.items()))


def docker_files(config: ExportConfig) -> dict[str, str]:
    files = generate(config)
    return {path: files[path] for path in DOCKER_FILES}


def to_zip(files: dict[str, str]) -> bytes:
    """The same bytes for the same files: sorted entries, fixed time and permissions."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path in sorted(files):
            entry = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o100644 << 16
            entry.create_system = 3
            archive.writestr(entry, files[path].encode("utf-8"))
    return buffer.getvalue()
