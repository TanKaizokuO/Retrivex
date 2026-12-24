"""Copy the pipeline code into the exported app as the package `ragcore`.

A whole module is copied with only its `retrivex` imports renamed. A module that drags the
server in (settings, database, HTTP API) is sliced instead: the named top-level definitions, what
they use in the same module, and the imports those need. Every copy is then checked: each import
of `ragcore` must resolve to a file and a name in the copy.

Pure: reads this package's own source and nothing else.
"""

import ast
from collections.abc import Iterable, Iterator, Sequence
from functools import lru_cache
from importlib import resources

PACKAGE = "retrivex"
VENDORED = "ragcore"


class VendorError(RuntimeError):
    """The vendored code would not be complete: a defect here, not in the user's pipeline."""


def _modules(prefix: str, names: str) -> tuple[str, ...]:
    return tuple(f"{prefix}/{name}" for name in names.split())


CORE: tuple[str, ...] = (
    *_modules(
        "chunking",
        "base text_utils headings context_text recursive fixed sentence paragraph heading_based "
        "code_aware sentence_window semantic contextual registry bridges",
    ),
    *_modules(
        "retrieval",
        "base tokens memory_backend strategies ensemble sentence_window augment registry",
    ),
    *_modules("generation", "prompts answer"),
    "cost/pricing",
    *_modules("ingest", "extraction extract_text extract_pdf extract_docx markdown"),
    *_modules("providers", "errors metering http embeddings/hash llm/openai_compat"),
)
HOSTED: tuple[str, ...] = ("providers/embeddings/hosted",)
LOCAL: tuple[str, ...] = ("providers/embeddings/local",)
RERANK: tuple[str, ...] = _modules("rerank", "base bm25 simple llm cascade cross_encoder")

SLICES: dict[str, tuple[str, ...]] = {
    "errors": ("ErrorCode", "STATUS_FOR_CODE", "AppError"),
    "providers/allowlist": ("model_not_allowed",),
    "providers/embeddings/base": ("Embedder", "EmbeddingModelSpec", "batched"),
    "providers/embeddings/catalogue": ("find_spec", "MODEL_ALIASES"),
    "providers/llm/base": (
        "LLM",
        "LLMResult",
        "LLMTask",
        "Message",
        "Usage",
        "RawCompletion",
        "BaseLLM",
        "estimate_cost",
        "parse_json_reply",
    ),
    "providers/llm/prompts": (
        "build_contextualize_messages",
        "parse_contextualize_hints",
        "build_pointwise_messages",
        "parse_pointwise_prompt",
        "build_listwise_messages",
        "parse_listwise_prompt",
        "build_multi_query_messages",
        "build_hyde_messages",
        "build_expansion_messages",
        "parse_query_prompt",
        "deterministic_context",
    ),
    "providers/llm/fake": (
        "FakeLLM",
        "_generic",
        "_answer",
        "_contextualize_chunk",
        "_multi_query",
        "_hyde",
        "_query_expansion",
        "_rerank_pointwise",
        "_rerank_listwise",
    ),
    "ingest/validation": ("detect_file_type", "sanitize_filename", "TEXT_TYPES"),
}


def read_source(module: str) -> str:
    """The source of `retrivex/<module>.py`."""
    path = resources.files(PACKAGE).joinpath(f"{module}.py")
    return path.read_text(encoding="utf-8")


def _bound(alias: ast.alias) -> str:
    return alias.asname or alias.name.split(".")[0]


def _defines(statement: ast.stmt) -> set[str]:
    """The names a top-level statement binds."""
    if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return {statement.name}
    if isinstance(statement, ast.Import | ast.ImportFrom):
        return {_bound(alias) for alias in statement.names}
    if isinstance(statement, ast.Assign | ast.AnnAssign):
        targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
        return {n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)}
    if isinstance(statement, ast.If | ast.Try):
        inner = [*statement.body, *statement.orelse]
        return {name for child in inner for name in _defines(child)}
    return set()


def _uses(statement: ast.stmt) -> set[str]:
    return {n.id for n in ast.walk(statement) if isinstance(n, ast.Name)}


def _is_docstring(statement: ast.stmt) -> bool:
    return isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant)


def _segment(lines: list[str], statement: ast.stmt) -> str:
    """The statement's own lines, with its decorators and the comment lines above it."""
    decorators = getattr(statement, "decorator_list", [])
    start = min([statement.lineno, *(d.lineno for d in decorators)]) - 1
    while start > 0 and lines[start - 1].lstrip().startswith("#"):
        start -= 1
    end = statement.end_lineno or statement.lineno
    return "\n".join(lines[start:end])


def _is_import(statement: ast.stmt) -> bool:
    return isinstance(statement, ast.Import | ast.ImportFrom)


def slice_module(source: str, names: Sequence[str]) -> str:
    """The definitions of `names` and everything they use in `source`, verbatim, in their
    original order, with only the imports they need."""
    tree = ast.parse(source)
    body = [s for s in tree.body if not _is_docstring(s)]
    future = [s for s in body if isinstance(s, ast.ImportFrom) and s.module == "__future__"]
    body = [s for s in body if s not in future]
    definitions: dict[str, list[int]] = {}
    for index, statement in enumerate(body):
        bound = _defines(statement)
        if not bound:  # would be dropped silently, and it may matter
            raise VendorError(f"cannot slice a module with a bare statement: line {index}")
        for name in bound:
            definitions.setdefault(name, []).append(index)

    missing = [name for name in names if name not in definitions]
    if missing:
        raise VendorError(f"not defined in the module: {', '.join(missing)}")
    needed: set[str] = set()
    kept: set[int] = set()
    queue = list(names)
    while queue:
        name = queue.pop()
        if name in needed or name not in definitions:
            continue
        needed.add(name)
        for index in definitions[name]:
            if index not in kept:
                kept.add(index)
                if not _is_import(body[index]):
                    queue.extend(_uses(body[index]))

    lines = source.split("\n")
    imports: list[str] = [_segment(lines, s) for s in future]
    blocks: list[str] = []
    for index in sorted(kept):
        statement = body[index]
        if isinstance(statement, ast.Import | ast.ImportFrom):
            used = [a for a in statement.names if _bound(a) in needed]
            if len(used) == len(statement.names):
                imports.append(_segment(lines, statement))
            elif isinstance(statement, ast.ImportFrom):
                reduced = ast.ImportFrom(statement.module, used, statement.level)
                imports.append(ast.unparse(reduced))
            else:
                imports.append(ast.unparse(ast.Import(used)))
        else:
            blocks.append(_segment(lines, statement))
    exported = [n for n in names if all(_is_import(body[i]) for i in definitions[n])]
    if exported:  # asked for and only imported: without this a linter calls the import unused
        blocks.append(f"__all__ = {exported!r}")
    header = '"""Excerpt: only what this app uses."""'
    return "\n\n".join([header, "\n".join(imports), *blocks]).strip() + "\n"


def _is_ours(module: str | None, package: str) -> bool:
    return module is not None and (module == package or module.startswith(f"{package}."))


def rewrite_imports(source: str) -> str:
    """`source` with `from retrivex...` turned into `from ragcore...` and nothing else changed."""
    lines = source.split("\n")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                raise VendorError("relative imports cannot be vendored")
            if _is_ours(node.module, PACKAGE):
                line = lines[node.lineno - 1].encode()
                head, tail = line[: node.col_offset], line[node.col_offset :]
                tail = tail.replace(f"from {PACKAGE}".encode(), f"from {VENDORED}".encode(), 1)
                lines[node.lineno - 1] = (head + tail).decode()
        elif isinstance(node, ast.Import) and any(_is_ours(a.name, PACKAGE) for a in node.names):
            raise VendorError("`import retrivex` cannot be vendored: use `from ... import`")
    return "\n".join(lines)


def _imports(tree: ast.Module) -> Iterator[ast.ImportFrom | ast.Import]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            yield node


def check_closure(files: dict[str, str]) -> None:
    """Every `ragcore` import in `files` names a file and a definition in `files`, and no
    `retrivex` import is left."""
    modules: dict[str, ast.Module] = {}
    for path, source in files.items():
        name = path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
        modules[name] = ast.parse(source)
    defined = {
        name: {bound for statement in tree.body for bound in _defines(statement)}
        for name, tree in modules.items()
    }
    for path, source in files.items():
        for node in _imports(ast.parse(source)):
            if isinstance(node, ast.Import):
                targets: Iterable[str] = [a.name for a in node.names]
            else:
                targets = [node.module or ""]
            for target in targets:
                if _is_ours(target, PACKAGE):
                    raise VendorError(f"{path} still imports {target}")
                if not _is_ours(target, VENDORED):
                    continue
                if target not in modules:
                    raise VendorError(f"{path} imports {target}, which is not vendored")
                if isinstance(node, ast.Import):
                    continue
                for alias in node.names:
                    if (
                        alias.name not in defined[target]
                        and f"{target}.{alias.name}" not in modules
                    ):
                        raise VendorError(f"{path}: {target} has no {alias.name}")


@lru_cache
def _vendored(hosted: bool, local: bool, rerank: bool) -> tuple[tuple[str, str], ...]:
    wanted = [*CORE]
    wanted += HOSTED if hosted else ()
    wanted += RERANK if rerank else ()
    wanted += LOCAL if local or rerank else ()  # cross_encoder asks whether the extra is there
    files: dict[str, str] = {}
    for module in [*wanted, *SLICES]:
        source = read_source(module)
        if module in SLICES:
            source = slice_module(source, SLICES[module])
        files[f"{VENDORED}/{module}.py"] = rewrite_imports(source)
    for path in list(files):
        parts = path.split("/")[:-1]
        for depth in range(1, len(parts) + 1):
            files.setdefault("/".join([*parts[:depth], "__init__.py"]), "")
    check_closure(files)
    return tuple(sorted(files.items()))


def vendored_files(*, hosted: bool, local: bool, rerank: bool) -> dict[str, str]:
    """Path in the export -> source, for a pipeline with these needs."""
    return dict(_vendored(hosted, local, rerank))
