"""The generated documents cannot drift from the code and the committed results, and the result
paragraph cannot say more than the results do."""

import copy
import re
import subprocess
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest

from retrivex import docs_sync
from retrivex.config import Settings
from retrivex.main import create_app

ROOT = docs_sync.ROOT
OUT_OF_DATE = "out of date: run `uv run retrivex docs` and commit the result"

PUBLIC_OUTSIDE_THE_GUIDE = {
    ("GET", "/api/v1/health"),
    ("GET", "/api/v1/health/ready"),
    ("POST", "/api/v1/auth/register"),
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/logout"),
    ("GET", "/api/v1/cost/pricing"),
    ("GET", "/api/v1/bench/summary"),
    ("GET", "/api/v1/bench/report"),
}


@cache
def _app() -> Any:
    return create_app(Settings(_env_file=None, app_name="Retrivex", environment="development"))


@cache
def _routes() -> list[docs_sync.Route]:
    return docs_sync.collect_routes(_app())


@cache
def _documents() -> dict[str, dict[str, Any]]:
    return docs_sync.load_results(ROOT)


# -- the files in the tree ------------------------------------------------------------------------


def test_the_api_doc_equals_the_rendered_routes() -> None:
    written = (ROOT / docs_sync.API_DOC).read_text(encoding="utf-8")
    assert written == docs_sync.render_api(_routes()), OUT_OF_DATE


def test_every_route_of_the_schema_appears_exactly_once() -> None:
    schema = {
        (method.upper(), path)
        for path, operations in _app().openapi()["paths"].items()
        for method in operations
    }
    rows = [(r.method, r.path.replace(":path}", "}")) for r in _routes()]
    assert len(rows) == len(set(rows))
    assert set(rows) == schema
    written = (ROOT / docs_sync.API_DOC).read_text(encoding="utf-8")
    for route in _routes():
        assert written.count(f"| {route.method} | `{route.path}` |") == 1, route


def test_only_the_listed_routes_are_public() -> None:
    public = {(r.method, r.path) for r in _routes() if r.auth == "public"}
    guide = {(r.method, r.path) for r in _routes() if r.path.startswith("/api/v1/guide/")}
    assert guide and {method for method, _ in guide} == {"GET"}
    assert public == PUBLIC_OUTSIDE_THE_GUIDE | guide


def test_auth_and_model_calls_are_read_from_the_route() -> None:
    by_key = {(r.method, r.path): r for r in _routes()}
    initialize = by_key["POST", "/api/v1/presets/initialize"]
    assert (initialize.auth, initialize.model_call) == ("admin", "no")
    query = by_key["POST", "/api/v1/projects/{project_id}/query"]
    assert (query.auth, query.model_call) == ("user", "yes")
    preview = by_key["POST", "/api/v1/preview/chunking"]
    assert (preview.auth, preview.model_call) == ("user", "if needed")


@pytest.mark.parametrize("name", [p.as_posix() for p in docs_sync.BLOCK_DOCS])
def test_the_generated_blocks_equal_a_fresh_rendering(name: str) -> None:
    path = ROOT / name
    if not path.is_file():
        pytest.skip(f"{name} is not written yet")
    text = path.read_text(encoding="utf-8")
    rendered = docs_sync.replace_blocks(
        text, lambda block: docs_sync.render_block(block, _documents())
    )
    assert rendered == text, OUT_OF_DATE


def test_the_readme_gives_the_verdict_before_its_first_section() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    top = text.split("\n## ", 1)[0]
    assert "<!-- generated:verdict -->" in top
    assert docs_sync.render_block("verdict", _documents()) in top


@pytest.mark.parametrize(
    ("name", "blocks"),
    [
        ("README.md", ["verdict", "results", "heldout"]),
        ("docs/write-up.md", ["verdict", "best-cells", "results", "contextual", "heldout"]),
    ],
)
def test_each_document_keeps_its_generated_blocks(name: str, blocks: list[str]) -> None:
    text = (ROOT / name).read_text(encoding="utf-8")
    assert re.findall(r"^<!-- generated:([a-z-]+) -->$", text, flags=re.M) == blocks


@pytest.mark.parametrize("name", sorted(docs_sync.BLOCKS))
def test_every_block_renders_from_the_committed_results(name: str) -> None:
    body = docs_sync.render_block(name, _documents())
    assert body.strip() == body and body
    assert "<!--" not in body


@pytest.mark.parametrize("name", ["results", "contextual", "best-cells"])
def test_the_caveats_stand_beside_every_in_sample_table(name: str) -> None:
    body = docs_sync.render_block(name, _documents())
    for part in (
        "written by AI agents",
        "9 documents and 75 answerable questions",
        "the language model is a stub",
        "one small local one",
        "search ran in memory",
    ):
        assert part in body, part


def test_the_hash_figures_stand_beside_the_real_embedder_figures() -> None:
    body = docs_sync.render_block("results", _documents())
    assert body.index("| `BAAI/bge-small-en-v1.5` |") < body.index("| `retrivex-hash-384` |")


# -- the result paragraph -------------------------------------------------------------------------


def _committed_comparison() -> dict[str, Any]:
    return copy.deepcopy(_documents()["heldout_comparison.json"])


def test_the_committed_verdict() -> None:
    text = docs_sync.render_block("verdict", _documents())
    assert text.startswith(
        "**The recommender is not shown to beat the fixed default "
        "(recursive 512/50, hybrid, no reranker). Use the default.**"
    )
    for part in (
        "`BAAI/bge-small-en-v1.5`",
        "4 groups",
        "0.773",
        "0.792",
        "-0.019",
        "In 3 of the 4 groups the recommendation is the default itself",
        "0.773 against 0.688",
    ):
        assert part in text, part
    assert not re.search(r"\b(it|recommender) beats\b", text)


@pytest.mark.parametrize(
    ("verdict", "finding"),
    [
        ("not_distinguished", "is not shown to beat"),
        ("worse", "does not beat"),
        ("lower", "does not beat"),
        ("same", "scored the same as"),
        ("higher", "too few to show that it is better. Use the default."),
        ("better", "scored higher than"),
        ("not_measured", "could not be compared"),
    ],
)
def test_the_held_out_verdict_follows_the_file(verdict: str, finding: str) -> None:
    comparison = _committed_comparison()
    comparison["differences"]["default"]["verdict"] = verdict
    text = docs_sync.recommender_verdict(comparison, [])
    assert finding in text
    assert "0.773" in text and "0.792" in text


def _calibration(recommended: float, default: float) -> dict[str, Any]:
    return {
        "rules_revision": 3,
        "environment": {
            "generated_at": "2026-01-01T00:00:00+00:00",
            "embedding_providers": {"some/embedder": "local"},
        },
        "headline": {
            "recommended_summary": {"groups": 4, "mean_regret": recommended},
            "default_summary": {"groups": 4, "mean_regret": default},
            "summary": {"mean_regret_of_grid": 0.104},
        },
    }


@pytest.mark.parametrize(
    ("recommended", "default", "finding"),
    [
        (0.115, 0.044, "does not beat the fixed default"),
        (0.050, 0.044, "shows no clear difference"),
        (0.038, 0.044, "shows no clear difference"),
        (0.029, 0.044, "That does not show that it beats the default."),
    ],
)
def test_the_in_sample_verdict(recommended: float, default: float, finding: str) -> None:
    text = docs_sync.recommender_verdict(None, [_calibration(recommended, default)])
    assert finding in text and "Use the default." in text
    assert "No independent test was run. In-sample figures, `some/embedder`" in text
    assert f"{recommended:.3f}" in text and f"{default:.3f}" in text and "0.104" in text


def test_the_held_out_result_wins_over_the_in_sample_one() -> None:
    text = docs_sync.recommender_verdict(_committed_comparison(), [_calibration(0.001, 0.9)])
    assert "Held-out test" in text
    assert "some/embedder" not in text and "0.001" not in text


def test_no_result_at_all_is_an_error() -> None:
    with pytest.raises(docs_sync.DocsError):
        docs_sync.recommender_verdict(None, [])


# -- markers and files ----------------------------------------------------------------------------


def test_markers_are_filled_and_kept() -> None:
    text = "a\n<!-- generated:x -->\nold\n<!-- /generated -->\nb\n"
    filled = docs_sync.replace_blocks(text, lambda name: f"new {name}\nmore")
    assert filled == "a\n<!-- generated:x -->\nnew x\nmore\n<!-- /generated -->\nb\n"
    assert docs_sync.replace_blocks(filled, lambda name: f"new {name}\nmore") == filled


@pytest.mark.parametrize(
    "text",
    [
        "<!-- generated:x -->\nbody",
        "<!-- /generated -->",
        "<!-- generated:x -->\n<!-- generated:y -->\n<!-- /generated -->",
    ],
)
def test_an_unpaired_marker_is_an_error(text: str) -> None:
    with pytest.raises(docs_sync.DocsError):
        docs_sync.replace_blocks(text, lambda name: name)


def test_an_unknown_block_is_an_error() -> None:
    with pytest.raises(docs_sync.DocsError):
        docs_sync.render_block("nope", _documents())


def test_sync_writes_then_checks_and_skips_a_missing_file(tmp_path: Path) -> None:
    (tmp_path / "bench").mkdir()
    (tmp_path / "bench" / "results").symlink_to(ROOT / "bench" / "results")
    readme = tmp_path / "README.md"
    readme.write_text("# X\n\n<!-- generated:verdict -->\n<!-- /generated -->\n", "utf-8")
    routes = _routes()

    assert docs_sync.sync(tmp_path, routes, check=True) == ["docs/api.md", "README.md"]
    assert not (tmp_path / "docs").exists()
    assert docs_sync.sync(tmp_path, routes, check=False) == ["docs/api.md", "README.md"]
    assert docs_sync.sync(tmp_path, routes, check=True) == []
    assert not (tmp_path / "docs" / "write-up.md").exists()
    assert "Use the default." in readme.read_text("utf-8")


# -- links ----------------------------------------------------------------------------------------

_CODE = re.compile(r"^(```|~~~).*?^\1[ \t]*$|`[^`\n]*`", flags=re.M | re.S)
_LINK = re.compile(r"\]\(\s*<?([^()<>\s]+)|^\[[^\]^]+\]:\s+(\S+)|\b(?:href|src)=\"([^\"]+)\"", re.M)


def _tracked() -> list[str]:
    """Every file git knows, as a path from the root."""
    listed = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout.split(b"\0")
    return [name.decode() for name in listed if name]


def _anchors(markdown: str) -> set[str]:
    """The heading anchors, as GitHub makes them."""
    seen: dict[str, int] = {}
    anchors: set[str] = set()
    without_fences = re.sub(r"^(```|~~~).*?^\1[ \t]*$", "", markdown, flags=re.M | re.S)
    for heading in re.findall(r"^#{1,6}[ \t]+(.+?)[ \t#]*$", without_fences, flags=re.M):
        text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)
        slug = re.sub(r"[^\w\- ]", "", text.lower()).replace(" ", "-")
        seen[slug] = seen.get(slug, -1) + 1
        anchors.add(f"{slug}-{seen[slug]}" if seen[slug] else slug)
    return anchors


def _broken_links(source: Path, markdown: str, tracked: set[Path]) -> list[str]:
    """The relative links of one Markdown file that lead to no tracked file or heading."""
    broken: list[str] = []
    for match in _LINK.finditer(_CODE.sub("", markdown)):
        link = next(group for group in match.groups() if group)
        if re.match(r"[a-z][a-z0-9+.-]*:", link):  # http:, https:, mailto:
            continue
        path, _, anchor = unquote(link).partition("#")
        target = (source.parent / path).resolve() if path else source
        missing = target not in tracked and not any(target in f.parents for f in tracked)
        heading = anchor and target.suffix == ".md" and not missing
        if missing or (heading and anchor not in _anchors(target.read_text(encoding="utf-8"))):
            broken.append(link)
    return broken


def test_every_relative_link_in_the_markdown_files_resolves() -> None:
    tracked = {(ROOT / name).resolve() for name in _tracked()}
    broken = {
        file.relative_to(ROOT).as_posix(): links
        for file in sorted(tracked)
        if file.suffix == ".md" and file.is_file()
        if (links := _broken_links(file, file.read_text(encoding="utf-8"), tracked))
    }
    assert broken == {}


def test_a_link_to_a_missing_file_or_heading_is_found(tmp_path: Path) -> None:
    page, other = tmp_path / "a.md", tmp_path / "docs" / "b.md"
    other.parent.mkdir()
    other.write_text("# B\n\n## Known limits\n\n## Known limits\n", "utf-8")
    text = (
        "# A `x`: y\n"
        "[ok](docs/b.md#known-limits) [ok](docs/b.md#known-limits-1) [ok](#a-x-y) [ok](docs) "
        "[ok](https://example.org/nothing) `[code](gone.md)`\n"
        "```\n[code](gone.md)\n```\n"
        "[no](gone.md) [no](docs/b.md#gone) [no](#gone) ![no](gone.png)\n"
    )
    page.write_text(text, "utf-8")
    assert _broken_links(page, text, {page, other}) == [
        "gone.md",
        "docs/b.md#gone",
        "#gone",
        "gone.png",
    ]


# -- public readiness -----------------------------------------------------------------------------

_HOME_PATH = re.compile(rb"/(?:home|Users)/[A-Za-z0-9_][A-Za-z0-9_.-]*")


def test_no_tracked_text_file_holds_a_home_directory_path() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout.split(b"\0")
    names = [name.decode() for name in tracked if name]
    assert "README.md" in names
    found: list[str] = []
    for name in names:
        # The one allowed file (P39 section 6, the owner decides what happens to it).
        if name == "RESEARCH.md":
            continue
        path = ROOT / name
        if not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" not in data and _HOME_PATH.search(data):
            found.append(name)
    assert found == []
