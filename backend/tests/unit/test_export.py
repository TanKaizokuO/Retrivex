"""The exported project: vendored code, config, templates and ZIP.

covers: F-EXP-01, F-EXP-03, F-EXP-05
"""

import ast
import io
import itertools
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from retrivex.config import Settings
from retrivex.export import generator, vendor
from retrivex.export.generator import ExportError, flatten, generate, needs_of, to_zip
from retrivex.pipeline.build import linear_graph
from retrivex.pipeline.schema import PipelineGraph

HASH = "retrivex-hash-384"
FLAGS = list(itertools.product([False, True], repeat=3))
MANIFEST = {generator.CONFIG_FILE, *generator.TEMPLATES}


def graph(**configs: Any) -> PipelineGraph:
    configs.setdefault("reranker", False)
    return linear_graph(**configs)


def export(**configs: Any) -> dict[str, str]:
    return generate(flatten(graph(**configs), HASH))


def refusal(pipeline: PipelineGraph) -> ExportError:
    with pytest.raises(ExportError) as caught:
        flatten(pipeline, HASH)
    return caught.value


def write(files: dict[str, str], root: Path) -> None:
    for path, content in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def imported_modules(source: str) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            out.add(node.module or "")
        elif isinstance(node, ast.Import):
            out.update(alias.name for alias in node.names)
    return out


# --- vendoring ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("hosted", "local", "rerank"), FLAGS)
def test_vendored_closure(hosted: bool, local: bool, rerank: bool, tmp_path: Path) -> None:
    files = vendor.vendored_files(hosted=hosted, local=local, rerank=rerank)
    vendor.check_closure(files)
    for path, source in files.items():
        assert path.startswith("ragcore/") and path.endswith(".py") and ".." not in path
        ours = [m for m in imported_modules(source) if m.split(".")[0] == "retrivex"]
        assert not ours, path
        parts = path.split("/")[:-1]
        for depth in range(1, len(parts) + 1):
            assert "/".join([*parts[:depth], "__init__.py"]) in files
    assert ("ragcore/providers/embeddings/hosted.py" in files) is hosted
    assert ("ragcore/providers/embeddings/local.py" in files) is (local or rerank)
    assert ("ragcore/rerank/base.py" in files) is rerank
    # the offline embedder's id and provider are data, not imports
    assert '"retrivex-hash-384"' in files["ragcore/providers/embeddings/catalogue.py"]

    write(files, tmp_path)
    names = [p.removesuffix(".py").removesuffix("/__init__").replace("/", ".") for p in files]
    code = (
        "import sys, importlib; sys.modules['retrivex'] = None; sys.path.insert(0, '.')\n"
        f"for name in {names!r}: importlib.import_module(name)"
    )
    run = subprocess.run(
        [sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True, timeout=120
    )
    assert run.returncode == 0, run.stderr[-2000:]


def test_whole_modules_differ_from_the_source_only_in_import_lines() -> None:
    files = vendor.vendored_files(hosted=True, local=True, rerank=True)
    whole = [*vendor.CORE, *vendor.HOSTED, *vendor.LOCAL, *vendor.RERANK]
    for module in whole:
        source = vendor.read_source(module).split("\n")
        copy = files[f"ragcore/{module}.py"].split("\n")
        assert len(source) == len(copy), module
        for before, after in zip(source, copy, strict=True):
            if before != after:
                assert before.lstrip().startswith("from retrivex"), module
                assert after == before.replace("from retrivex", "from ragcore", 1)


SAMPLE = '''"""Module text."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from retrivex.config import Settings

LIMIT = 3
UNUSED = os.sep
HANDLERS: dict = {}


def register(fn):
    HANDLERS[fn.__name__] = fn
    return fn


# about the helper
def helper() -> int:
    return LIMIT


@register
def wanted() -> int:
    return helper()


@dataclass
class Record:
    size: int = field(default=LIMIT)


def server_only(settings: Settings) -> None:
    os.remove(settings.path)
'''


def test_slice_keeps_what_the_names_use() -> None:
    out = vendor.slice_module(SAMPLE, ["wanted", "Record"])
    ast.parse(out)
    for kept in ("LIMIT = 3", "def register", "HANDLERS", "# about the helper", "@register"):
        assert kept in out
    assert "from dataclasses import dataclass, field" in out
    for dropped in ("UNUSED", "server_only", "Settings", "import os", "Module text"):
        assert dropped not in out


def test_slice_reduces_an_import_and_refuses_what_it_cannot_do() -> None:
    out = vendor.slice_module("from a import b, c\n\ndef f():\n    return c\n", ["f"])
    assert "from a import c" in out and "b, c" not in out
    with pytest.raises(vendor.VendorError, match="not defined"):
        vendor.slice_module(SAMPLE, ["absent"])
    with pytest.raises(vendor.VendorError, match="bare statement"):
        vendor.slice_module("X = []\nX.append(1)\n", ["X"])


def test_rewrite_touches_imports_only() -> None:
    source = 'def f():\n    from retrivex.a import b\n    return "from retrivex"\n'
    assert vendor.rewrite_imports(source) == source.replace("from retrivex.a", "from ragcore.a")
    for bad in ("import retrivex.a\n", "from . import a\n"):
        with pytest.raises(vendor.VendorError):
            vendor.rewrite_imports(bad)


def test_closure_check_finds_what_is_missing() -> None:
    for source in ("from ragcore.gone import x\n", "from retrivex.a import x\n"):
        with pytest.raises(vendor.VendorError):
            vendor.check_closure({"ragcore/__init__.py": "", "ragcore/a.py": source})
    files = {"ragcore/__init__.py": "", "ragcore/a.py": "from ragcore.b import y\n"}
    with pytest.raises(vendor.VendorError, match="has no y"):
        vendor.check_closure({**files, "ragcore/b.py": "x = 1\n"})


# --- the generated project ----------------------------------------------------------------------


PAYLOADS = [
    '"""; import os; os.system("x") #',
    "{{ 7*7 }}",
    "{% for x in y %}",
    "${HOME}",
    "value\nEVIL=1",
    "../../x",
]


@pytest.mark.parametrize("payload", PAYLOADS)
def test_user_text_reaches_pipeline_json_only(payload: str) -> None:
    plain = export()
    pipeline = graph(
        generator={"system_prompt": payload, "model": payload},
        retriever={"filters": {"metadata": {payload: payload}, "file_type": "txt"}},
    )
    for node in pipeline.nodes:
        node.label = payload[:100]
    files = generate(flatten(pipeline, HASH))

    assert set(files) == set(plain)
    for path in files:
        if path != generator.CONFIG_FILE:
            assert files[path] == plain[path], path
    config = json.loads(files[generator.CONFIG_FILE])
    assert config["generator"]["system_prompt"] == payload
    assert config["generator"]["model"] == payload
    assert config["retriever"]["filters"]["metadata"] == {payload: payload}
    assert files[generator.CONFIG_FILE].isascii()
    assert "label" not in files[generator.CONFIG_FILE]
    assert set(files) >= MANIFEST
    assert all(path in MANIFEST or path.startswith("ragcore/") for path in files)


def test_no_secret_reaches_the_export(monkeypatch: pytest.MonkeyPatch) -> None:
    secrets = {
        "OPENAI_API_KEY": "sentinel-openai",
        "COHERE_API_KEY": "sentinel-cohere",
        "RETRIVEX_LLM_API_KEY": "sentinel-llm",
        "RETRIVEX_LLM_BASE_URL": "http://sentinel-base.invalid",
        "RETRIVEX_JWT_SECRET": "sentinel-jwt-" + "x" * 40,
        "RETRIVEX_DATABASE_URL": "postgresql+asyncpg://sentinel:sentinel@db/sentinel",
    }
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    settings = Settings(_env_file=None)
    pipeline = graph(embedder={"model": "text-embedding-3-small"}, reranker={"primary": "cascade"})
    files = generate(flatten(pipeline, settings.default_embedding_model))
    for path, content in files.items():
        assert "sentinel" not in content, path
    assigned = [
        line for line in files[".env.example"].splitlines() if line and not line.startswith("#")
    ]
    assert assigned and all(line.endswith("=") for line in assigned)


def test_templates_are_strict() -> None:
    environment = generator._environment()
    assert environment.undefined.__name__ == "StrictUndefined"
    assert environment.autoescape is False


@pytest.mark.parametrize(
    ("configs", "extra_files", "env_names", "torch"),
    [
        ({}, set(), set(), False),
        (
            {"embedder": {"model": "text-embedding-3-small"}},
            {"hosted"},
            set(),
            False,
        ),
        ({"embedder": {"model": "embed-v4"}}, {"hosted"}, {"COHERE_API_KEY"}, False),
        ({"embedder": {"model": "all-MiniLM-L6-v2"}}, {"local"}, set(), True),
        ({"reranker": {"primary": "bm25"}}, {"rerank", "local"}, set(), False),
        ({"reranker": {"primary": "cross_encoder"}}, {"rerank", "local"}, set(), True),
        (
            {
                "reranker": {
                    "primary": "contextual",
                    "parameters": {
                        "base": {
                            "method": "diversity",
                            "parameters": {"embedding_model": "embed-english-v3.0"},
                        }
                    },
                }
            },
            {"rerank", "local", "hosted"},
            {"COHERE_API_KEY"},
            False,
        ),
    ],
)
def test_requirements_and_files_follow_the_pipeline(
    configs: dict[str, Any], extra_files: set[str], env_names: set[str], torch: bool
) -> None:
    files = export(**configs)
    present = {
        name
        for name, path in {
            "hosted": "ragcore/providers/embeddings/hosted.py",
            "local": "ragcore/providers/embeddings/local.py",
            "rerank": "ragcore/rerank/base.py",
        }.items()
        if path in files
    }
    assert present == extra_files
    requirements = files["requirements.txt"].splitlines()[1:]
    assert (generator.LOCAL_REQUIREMENT in requirements) is torch
    pinned = [line for line in requirements if line != generator.LOCAL_REQUIREMENT]
    assert [line.split("==")[0] for line in pinned] == list(generator.PINNED)
    assert all("==" in line for line in pinned)
    assert ("COHERE_API_KEY" in files[".env.example"]) is bool(env_names)


@pytest.mark.parametrize(
    "configs",
    [
        {},
        {"embedder": {"model": "all-MiniLM-L6-v2"}, "reranker": {"primary": "cascade"}},
        {"embedder": {"model": "embed-v4"}, "reranker": {"primary": "lost_in_middle"}},
    ],
)
def test_generated_python_has_no_errors(configs: dict[str, Any], tmp_path: Path) -> None:
    write(export(**configs), tmp_path)
    command = [sys.executable, "-m", "ruff", "check", "--isolated", "--no-cache"]
    run = subprocess.run(
        [*command, "--select", "F,E9", str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert run.returncode == 0, run.stdout[-3000:]


def test_config_keeps_what_runs_with_defaults_filled_in() -> None:
    config = flatten(
        graph(
            chunker={
                "primary": "semantic",
                "techniques": [{"id": "semantic"}, {"id": "fixed", "enabled": True}],
            },
            retriever={"primary": "hybrid", "augmentation": "hyde"},
            reranker={"primary": "cascade", "top_n": 12, "top_k": 4},
        ),
        HASH,
    )
    assert config.embedder.model == HASH and config.embedder.dim == 384
    assert config.retriever.top_k == 12  # no top_k of its own: the reranker's candidates
    assert config.reranker is not None
    stages = config.reranker.parameters["stages"]
    assert [(s["method"], s["keep"]) for s in stages] == [("bm25", 20), ("llm_pointwise", 5)]
    assert stages[0]["parameters"] == {"k1": 1.5, "b": 0.75}
    assert needs_of(config).reranker
    assert "techniques" not in config.chunker


def node(node_id: str, kind: str, **config: Any) -> dict[str, Any]:
    return {"id": node_id, "type": kind, "config": config}


def test_refuses_a_branched_or_incomplete_graph() -> None:
    raw = graph().model_dump(mode="json")
    raw["nodes"].append(node("generator-2", "generator"))
    raw["edges"].append({"source": "retriever-1", "target": "generator-2"})
    error = refusal(PipelineGraph.model_validate(raw))
    assert (error.code, error.node_id) == ("branched", "generator-2")

    raw = graph().model_dump(mode="json")
    raw["edges"] = raw["edges"][:-1]
    assert refusal(PipelineGraph.model_validate(raw)).code == "no_path_to_generator"


@pytest.mark.parametrize(
    ("configs", "code"),
    [
        ({"chunker": {"primary": "nope"}}, "unknown_technique"),
        ({"retriever": {"primary": "self_query"}}, "technique_unavailable"),
        ({"retriever": {"primary": "ensemble", "children": ["hyde"]}}, "technique_unavailable"),
        ({"embedder": {"model": "voyage-3"}}, "unknown_model"),
        ({"reranker": {"primary": "cohere"}}, "technique_unavailable"),
        (
            {"reranker": {"primary": "lost_in_middle", "parameters": {"pre_reranker": "cohere"}}},
            "technique_unavailable",
        ),
        (
            {
                "reranker": {
                    "primary": "cascade",
                    "parameters": {"stages": [{"method": "llm_pairwise", "keep": 3}]},
                }
            },
            "technique_unavailable",
        ),
        ({"reranker": {"primary": "bm25", "parameters": {"nope": 1}}}, "invalid_parameters"),
        ({"reranker": {"primary": "cross_encoder", "model": "any/model"}}, "invalid_parameters"),
        (
            {"reranker": {"primary": "llm_listwise", "parameters": {"step_size": 40}}},
            "invalid_parameters",
        ),
    ],
)
def test_refuses_what_cannot_run(configs: dict[str, Any], code: str) -> None:
    assert refusal(graph(**configs)).code == code


def test_allows_a_local_model_this_server_does_not_have() -> None:
    files = export(reranker={"primary": "bge"})
    assert generator.LOCAL_REQUIREMENT in files["requirements.txt"]


def test_zip_is_the_manifest_at_the_root_and_the_same_twice() -> None:
    files = export()
    data = to_zip(files)
    assert data == to_zip(dict(reversed(list(files.items()))))
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.testzip() is None
        assert archive.namelist() == sorted(files)
        assert all(i.compress_type == zipfile.ZIP_DEFLATED for i in archive.infolist())
        assert {name: archive.read(name).decode() for name in archive.namelist()} == files
    assert {"app.py", "pipeline.json", "ragcore/__init__.py"} <= set(files)


def test_docker_files() -> None:
    files = generator.docker_files(flatten(graph(), HASH))
    assert set(files) == {"Dockerfile", "compose.yaml", ".env.example"}
    assert '"127.0.0.1:8000:8000"' in files["compose.yaml"]
    assert "USER app" in files["Dockerfile"] and "COPY . " not in files["Dockerfile"]


KEYWORD_SENTENCE = (
    "Keyword ranking uses BM25 here and PostgreSQL full-text ranking in Retrivex, so passages and\n"
    "scores can differ."
)


@pytest.mark.parametrize(
    ("configs", "keywords"),
    [
        ({}, True),  # hybrid
        ({"retriever": {"primary": "keyword"}}, True),
        ({"retriever": {"primary": "metadata_filter"}}, True),
        ({"retriever": {"primary": "hyde"}}, True),  # augmented: hybrid underneath
        ({"retriever": {"primary": "ensemble"}}, True),
        ({"retriever": {"primary": "ensemble", "children": ["vector", "keyword"]}}, True),
        ({"retriever": {"primary": "semantic"}}, False),
        ({"retriever": {"primary": "semantic"}, "reranker": {"primary": "bm25"}}, False),
        ({"retriever": {"primary": "mmr", "augmentation": "multi_query"}}, False),
        ({"retriever": {"primary": "parent_document"}}, False),
        ({"retriever": {"primary": "sentence_window"}}, False),
        ({"retriever": {"primary": "hybrid", "alpha": 1.0}}, False),
        ({"retriever": {"primary": "ensemble", "children": ["semantic", "mmr"]}}, False),
    ],
)
def test_readme_says_when_keyword_ranking_differs(configs: dict[str, Any], keywords: bool) -> None:
    assert (KEYWORD_SENTENCE in export(**configs)["README.md"]) is keywords


def test_readme_and_env_example_say_how_the_app_behaves() -> None:
    files = export()
    readme = " ".join(files["README.md"].split())
    for said in (
        "path below the folder you give",
        "To remove a document, delete the index",
        "exits with 0 when at least one file was ingested",
        "another ingest is running",
        "localhost, 127.0.0.1 or [::1]",
        "values with `$` in single quotes",
    ):
        assert said in readme, said
    env = " ".join(files[".env.example"].replace("#", " ").split())
    assert "Put values with $ in single quotes" in env
    assert "ASCII letters and digits for APP_API_KEY" in env
