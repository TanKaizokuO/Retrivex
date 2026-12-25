"""Documentation written from the code and from the committed results (`retrivex docs`).

`docs/api.md` comes from the application's routes. The blocks between `<!-- generated:NAME -->`
and `<!-- /generated -->` in `README.md` and `docs/write-up.md` come from `bench/results/`. No
database, network or model is used, and `tests/unit/test_docs_sync.py` fails when a file and its
source differ.
"""

import inspect
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import iter_route_contexts

from retrivex.auth.deps import current_user, require_admin
from retrivex.bench import calibrate, committed, report
from retrivex.bench.config import SweepSpec
from retrivex.bench.heldout import LIMITATIONS, headline_spec
from retrivex.ratelimit import check_model_call_limit, limit_model_calls

ROOT = Path(__file__).resolve().parents[3]
API_DOC = Path("docs/api.md")
BLOCK_DOCS = (Path("README.md"), Path("docs/write-up.md"))
RESULTS_DIR = Path("bench/results")

# The report's margin: mean regret closer than this is no clear difference.
MARGIN = report.CHANCE_MARGIN
DEFAULT_NAME = "recursive 512/50, hybrid, no reranker"


class DocsError(Exception):
    """A source that cannot be read, or a marker that cannot be filled."""


# -- the API reference ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Route:
    tag: str
    method: str
    path: str
    auth: str  # public | user | admin
    model_call: str  # yes | if needed | no
    summary: str


def _calls(dependant: Dependant) -> Iterator[object]:
    """Every callable in a route's dependency tree."""
    for child in dependant.dependencies:
        yield child.call
        yield from _calls(child)


def _auth(calls: set[object]) -> str:
    if require_admin in calls:
        return "admin"
    return "user" if current_user in calls else "public"


def _model_call(calls: set[object], endpoint: Callable[..., Any]) -> str:
    """`yes`: counted against the model-call limit before the handler runs. `if needed`: the
    handler counts it itself, only for a request that needs a model."""
    if limit_model_calls in calls:
        return "yes"
    source = inspect.getsource(inspect.unwrap(endpoint))
    return "if needed" if f"{check_model_call_limit.__name__}(" in source else "no"


def _summary(endpoint: Callable[..., Any], name: str) -> str:
    """The first sentence of the handler's docstring, else its name in words."""
    doc = inspect.getdoc(endpoint) or ""
    paragraph = " ".join(doc.split("\n\n")[0].split())
    if not paragraph:
        return name.replace("_", " ").capitalize()
    return re.split(r"(?<=\.)\s+(?=[A-Z`])", paragraph)[0]


def collect_routes(app: FastAPI) -> list[Route]:
    """Every documented route of `app`, sorted by tag, path and method."""
    routes: list[Route] = []
    for context in iter_route_contexts(app.routes):
        if not getattr(context, "include_in_schema", False):
            continue
        calls = set(_calls(context.dependant))
        endpoint = context.endpoint
        assert endpoint is not None and context.path is not None
        for method in sorted(context.methods or ()):
            routes.append(
                Route(
                    tag=str(context.tags[0]) if context.tags else "other",
                    method=method,
                    path=context.path,
                    auth=_auth(calls),
                    model_call=_model_call(calls, endpoint),
                    summary=_summary(endpoint, context.name or ""),
                )
            )
    return sorted(routes, key=lambda r: (r.tag, r.path, r.method))


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def render_api(routes: Sequence[Route]) -> str:
    """docs/api.md."""
    public = sum(1 for r in routes if r.auth == "public")
    lines = [
        "# HTTP API",
        "",
        "Generated from the application's routes by `retrivex docs`. Do not edit by hand.",
        "",
        f"{len(routes)} routes, {public} of them public. A running API also serves the full "
        "request and response schemas at `/api/docs`.",
        "",
        "- **Auth.** `public`: no sign-in. `user`: a Bearer token or the session cookie. "
        "`admin`: a signed-in administrator. Another user's resource answers 404.",
        "- **Model call.** `yes`: the request counts against the caller's model-call limit before "
        "it is served. `if needed`: it counts only when the request needs a model. `no`: the route "
        "is not limited. With the offline default providers no call leaves the machine.",
    ]
    tag = None
    for route in routes:
        if route.tag != tag:
            tag = route.tag
            lines += [
                "",
                f"## {tag}",
                "",
                "| method | path | auth | model call | summary |",
                "|---|---|---|---|---|",
            ]
        lines.append(
            f"| {route.method} | `{route.path}` | {route.auth} | {route.model_call} | "
            f"{_cell(route.summary)} |"
        )
    return "\n".join(lines) + "\n"


# -- the committed results ------------------------------------------------------------------------


def load_results(root: Path) -> dict[str, dict[str, Any]]:
    """Directory or file name -> document, for everything committed under `bench/results/`."""
    documents: dict[str, dict[str, Any]] = {}
    for entry in committed.load_committed(root / RESULTS_DIR):
        if entry["document"] is None:
            raise DocsError(f"cannot read the committed result '{entry['source']}'")
        documents[entry["source"]] = entry["document"]
    return documents


def _newest_per_embedder(documents: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Per embedder the newest document of the highest rules revision, real embedders first."""
    seen: dict[str, Mapping[str, Any]] = {}
    for document in report._current(documents):
        seen.setdefault(report._embedder(document)[0], document)
    return list(seen.values())


def _of_kind(documents: Mapping[str, Mapping[str, Any]], kind: str) -> list[Mapping[str, Any]]:
    return [d for d in documents.values() if d.get("kind") == kind]


def _calibrations(documents: Mapping[str, Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The in-sample calibrations; a held-out one never counts."""
    in_sample = [
        d
        for source, d in documents.items()
        if d.get("kind") == "calibration"
        and not source.startswith(committed.HOLDOUT_PREFIX)
        and d["environment"].get("in_sample") is not False
    ]
    return _newest_per_embedder(in_sample)


def _num(value: float) -> str:
    return f"{value:.3f}"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# -- the verdict ----------------------------------------------------------------------------------


def _against_default(verdict: str, groups: int) -> tuple[str, str]:
    """(finding, advice) for the held-out verdict against the fixed default."""
    default = f"the fixed default ({DEFAULT_NAME})"
    use = "Use the default."
    check = "Compare it with the default on your own documents before relying on it."
    return {
        "not_distinguished": (f"The recommender is not shown to beat {default}.", use),
        "worse": (f"The recommender does not beat {default}: it scored lower.", use),
        "lower": (
            f"The recommender does not beat {default}: it scored lower in these {groups} groups.",
            use,
        ),
        "same": (
            f"The recommender scored the same as {default} in every group, so its advice added "
            "nothing that could be measured.",
            use,
        ),
        "higher": (
            f"The recommender scored higher than {default} in these {groups} groups, which are "
            "too few to show that it is better.",
            use,
        ),
        "better": (f"The recommender scored higher than {default} on held-out documents.", check),
        "not_measured": (f"The recommender could not be compared with {default}.", use),
    }[verdict]


def _against_random(difference: Mapping[str, Any], mine: float, random: float) -> str:
    groups = difference["n"]
    figures = (
        f"({_num(mine)} against {_num(random)}; higher in {_plural(difference['won'], 'group')}, "
        f"equal in {difference['tied']}, lower in {difference['lost']})"
    )
    phrase = {
        "better": "it was higher than a randomly chosen configuration",
        "higher": "it was higher than a randomly chosen configuration",
        "worse": "it was lower than a randomly chosen configuration",
        "lower": "it was lower than a randomly chosen configuration",
        "same": "it scored the same as a randomly chosen configuration",
        "not_distinguished": "it is not shown to differ from a randomly chosen configuration",
    }[difference["verdict"]]
    return f"Averaged over {_plural(groups, 'group')}, {phrase} {figures}."


def _held_out_verdict(comparison: Mapping[str, Any]) -> str:
    """Only what `heldout_comparison.json` states: its verdicts and its figures."""
    against = comparison["differences"]["default"]
    groups = comparison["group_count"]
    arms = comparison["arms"]
    is_default = comparison["groups_recommending_default"]
    finding, advice = _against_default(against["verdict"], against["n"])
    sentences = [f"**{finding} {advice}**"]
    where = (
        f"Held-out test, `{comparison['embedding_model']}` embeddings, "
        f"{_plural(groups, 'group')} of documents"
    )
    if against["n"]:
        mine, theirs = arms["r4"]["mean_mrr"], arms["default"]["mean_mrr"]
        sentences.append(
            f"{where}: mean MRR@10 (higher is better) was {_num(mine)} for the recommender and "
            f"{_num(theirs)} for the default, a difference of {against['mean']:+.3f}. The "
            f"recommender was higher in {_plural(against['won'], 'group')}, equal in "
            f"{against['tied']} and lower in {against['lost']}."
        )
        sentences.append(
            f"In {is_default} of the {groups} groups the recommendation is the default itself, so "
            "there the test cannot separate the two."
        )
    else:
        sentences.append(f"{where}: no group could be measured against the default.")
    random = comparison["differences"]["random"]
    if random["n"]:
        sentences.append(
            _against_random(random, arms["r4"]["mean_mrr"], arms["random"]["mean_mrr"])
        )
    if against["too_few_groups"]:
        sentences.append(
            f"With only {_plural(against['n'], 'group')}, no interval here is reliable."
        )
    return " ".join(sentences)


def _in_sample_verdict(calibration: Mapping[str, Any]) -> str:
    headline = calibration["headline"]
    mine = headline["recommended_summary"]["mean_regret"]
    theirs = headline["default_summary"]["mean_regret"]
    random = headline["summary"]["mean_regret_of_grid"]
    groups = headline["recommended_summary"]["groups"]
    default = f"the fixed default ({DEFAULT_NAME})"
    if mine - theirs > MARGIN:
        finding = f"The recommender does not beat {default}."
    elif theirs - mine > MARGIN:
        finding = (
            f"The recommender had less regret than {default} on the documents its rules were "
            "chosen on. That does not show that it beats the default."
        )
    else:
        finding = f"The recommender shows no clear difference from {default}."
    return (
        f"**{finding} Use the default.** No independent test was run. In-sample figures, "
        f"`{report._embedder(calibration)[0]}` embeddings, "
        f"{_plural(groups, 'group')} of documents: mean regret in MRR@10 (lower is better) "
        f"{_num(mine)} for the recommender, {_num(theirs)} for the default and {_num(random)} "
        "for a randomly chosen configuration."
    )


def recommender_verdict(
    comparison: Mapping[str, Any] | None, calibrations: Sequence[Mapping[str, Any]]
) -> str:
    """The result paragraph. The held-out comparison decides when there is one; otherwise the
    in-sample calibration of a real embedder with the newest rules, labelled as such."""
    if comparison is not None:
        return _held_out_verdict(comparison)
    current = _newest_per_embedder(calibrations)
    if not current:
        raise DocsError("no committed result to write the verdict from")
    return _in_sample_verdict(current[0])


# -- the tables -----------------------------------------------------------------------------------


def _parity_gap(documents: Mapping[str, Mapping[str, Any]]) -> float | None:
    """The largest MRR@10 difference between the two search backends in the parity results."""
    gaps = [
        abs(backends["memory"]["mrr@10"] - backends["postgres"]["mrr@10"])
        for document in _of_kind(documents, "backend_parity")
        for backends in document["results"].values()
    ]
    return max(gaps, default=None)


def _memory_caveat(documents: Mapping[str, Mapping[str, Any]]) -> str:
    gap = _parity_gap(documents)
    measured = "" if gap is None else f" (largest measured difference {_num(gap)} MRR@10)"
    return f"search ran in memory, not in the product's Postgres{measured}"


def _caveats(documents: Mapping[str, Mapping[str, Any]], stub: str) -> str:
    """The limits that belong beside every in-sample table."""
    calibration = _calibrations(documents)[0]
    files = sum(len(g["documents"]) for g in calibration["groups"])
    answerable = sum(g["golden_counts"]["answerable"] for g in calibration["groups"])
    return (
        "Caveats: the questions and their labels were written by AI agents, not by people; "
        f"{files} documents and {answerable} answerable questions; the language model is a stub"
        f"{stub}; the only real embedding model is one small local one, and "
        f"`retrivex-hash-384` hashes tokens and is not a semantic model; "
        f"{_memory_caveat(documents)}."
    )


def _results_block(documents: Mapping[str, Mapping[str, Any]]) -> str:
    calibrations = _calibrations(documents)
    cells = calibrations[0]["headline"]["cells"]
    lines = [
        "In-sample calibration: the rules were chosen on these same documents, so this table is "
        "not a test of the recommender. Mean regret in MRR@10 (the gap to the best configuration "
        f"of each group; lower is better), {cells} configurations per group.",
        "",
        "| embedder | rules revision | groups | recommender | fixed default | random |",
        "|---|---|---|---|---|---|",
    ]
    for document in calibrations:
        headline = document["headline"]
        lines.append(
            f"| `{report._embedder(document)[0]}` | {report._revision(document)} | "
            f"{headline['recommended_summary']['groups']} | "
            f"{_num(headline['recommended_summary']['mean_regret'])} | "
            f"{_num(headline['default_summary']['mean_regret'])} | "
            f"{_num(headline['summary']['mean_regret_of_grid'])} |"
        )
    stub = ", so the configurations it would rerank are left out of this table"
    return "\n".join([*lines, "", _caveats(documents, stub)])


def _heldout_block(documents: Mapping[str, Mapping[str, Any]]) -> str:
    comparison = documents.get(committed.COMPARISON_FILE)
    if comparison is None:
        return "No independent test was run."
    groups = comparison["group_count"]
    names = {
        "r4": f"Recommender (rules revision {comparison['rules_revision']['r4']})",
        "r3": f"Previous rules (revision {comparison['rules_revision']['r3']})",
        "default": f"Fixed default: {DEFAULT_NAME}",
        "random": "Randomly chosen configuration (expected value)",
    }
    lines = [
        f"Held-out test, run once, `{comparison['embedding_model']}` embeddings, "
        f"{_plural(groups, 'group')} of documents. Higher MRR@10 and lower regret are better.",
        "",
        "| choice | groups | mean MRR@10 | mean regret |",
        "|---|---|---|---|",
    ]
    for key in ("r4", "default", "random", "r3"):
        arm = comparison["arms"][key]
        if not arm["groups"]:
            lines.append(f"| {names[key]} | 0 | not measured | not measured |")
            continue
        lines.append(
            f"| {names[key]} | {arm['groups']} | {_num(arm['mean_mrr'])} | "
            f"{_num(arm['mean_regret'])} |"
        )
    questions = sum(g["questions"] for g in comparison["groups"])
    files = sum(g["documents"] for g in comparison["groups"])
    caveats = LIMITATIONS.format(n=groups).replace(
        "in-memory search, not Postgres", _memory_caveat(documents)
    )
    return "\n".join([*lines, "", f"{files} documents, {questions} questions. {caveats}"])


def _contextual_block(documents: Mapping[str, Mapping[str, Any]]) -> str:
    lines = [
        "Contextual chunking against plain recursive chunks, same questions. The context is the "
        "document title, the heading path and the section's first sentence, not text written by a "
        "language model. failure@20 is 1 - recall@20 (lower is better); MRR@10 higher is better.",
        "",
        "| embedder | retriever | reranker | failure@20 plain | failure@20 contextual | "
        "MRR@10 plain | MRR@10 contextual |",
        "|---|---|---|---|---|---|---|",
    ]
    few = False
    for document in _newest_per_embedder(_of_kind(documents, "contextual_ab")):
        for arm in document["comparison"]["arms"]:
            plain, contextual = arm["baseline"], arm["contextual"]
            mark = ""
            if plain["missed_items@20"] < report.MIN_MISSED_ITEMS:
                few, mark = True, " †"
            lines.append(
                f"| `{report._embedder(document)[0]}` | {arm['retriever']} | {arm['reranker']} | "
                f"{plain['failure_rate@20']:.1%}{mark} | {contextual['failure_rate@20']:.1%} | "
                f"{_num(plain['mrr@10'])} | {_num(contextual['mrr@10'])} |"
            )
    if few:
        lines += [
            "",
            f"† Plain chunks missed fewer than {report.MIN_MISSED_ITEMS} questions, too few to "
            "compare failure rates.",
        ]
    return "\n".join([*lines, "", _caveats(documents, " and no configuration here uses it")])


def _best_cells_block(documents: Mapping[str, Mapping[str, Any]], shown: int = 5) -> str:
    """The configurations with the highest mean MRR@10 over the groups, beside the default."""
    calibration = _calibrations(documents)[0]
    model = report._embedder(calibration)[0]
    spec = headline_spec(SweepSpec.model_validate(calibration["spec"]))
    default = calibrate._default_cell(spec, calibrate.offline_settings(model))
    kept = {c.config_id for c in spec.configs()}
    groups = calibration["groups"]
    scores: dict[str, list[float]] = {}
    labels: dict[str, str] = {}
    for group in groups:
        for cell in group["cells"]:
            if cell["id"] in kept and cell["status"] == "ok":
                scores.setdefault(cell["id"], []).append(cell["metrics"][report.MRR_KEY])
                labels[cell["id"]] = report._short_cell(cell["label"])
    means = {i: sum(v) / len(v) for i, v in scores.items() if len(v) == len(groups)}
    order = sorted(means, key=lambda i: (-means[i], labels[i]))

    def row(cell_id: str) -> str:
        rank = 1 + sum(1 for v in means.values() if v > means[cell_id] + 1e-9)
        mark = " (the fixed default)" if cell_id == default else ""
        return f"| {rank} | {labels[cell_id]}{mark} | {_num(means[cell_id])} |"

    lines = [
        f"Mean MRR@10 over {_plural(len(groups), 'group')}, `{model}` embeddings, "
        f"{len(means)} configurations (chunking, retrieval, reranker). In-sample: the highest of "
        f"{len(means)} on {len(groups)} small groups flatters itself.",
        "",
        "| rank | configuration | mean MRR@10 |",
        "|---|---|---|",
        *[row(i) for i in order[:shown]],
    ]
    if default in means and default not in order[:shown]:
        lines.append(row(default))
    stub = ", so the configurations it would rerank are left out"
    return "\n".join([*lines, "", _caveats(documents, stub)])


def _verdict_block(documents: Mapping[str, Mapping[str, Any]]) -> str:
    return recommender_verdict(documents.get(committed.COMPARISON_FILE), _calibrations(documents))


BLOCKS: dict[str, Callable[[Mapping[str, Mapping[str, Any]]], str]] = {
    "verdict": _verdict_block,
    "results": _results_block,
    "heldout": _heldout_block,
    "contextual": _contextual_block,
    "best-cells": _best_cells_block,
}


def render_block(name: str, documents: Mapping[str, Mapping[str, Any]]) -> str:
    if name not in BLOCKS:
        raise DocsError(f"unknown generated block '{name}' (known: {', '.join(sorted(BLOCKS))})")
    return BLOCKS[name](documents)


# -- the markers ----------------------------------------------------------------------------------

_OPEN = re.compile(r"^<!-- generated:([a-z0-9-]+) -->$")
_CLOSE = "<!-- /generated -->"


def replace_blocks(text: str, render: Callable[[str], str]) -> str:
    """`text` with the body of every marked block rendered again. A marker is a whole line; one
    without its partner is an error."""
    out: list[str] = []
    open_block: str | None = None
    for line in text.split("\n"):
        match = _OPEN.match(line)
        if open_block is not None:
            if match:
                raise DocsError(f"block '{open_block}' is not closed")
            if line == _CLOSE:
                out.append(line)
                open_block = None
            continue
        if line == _CLOSE:
            raise DocsError("a closing marker without an opening one")
        out.append(line)
        if match:
            open_block = match.group(1)
            out += render(open_block).split("\n")
    if open_block is not None:
        raise DocsError(f"block '{open_block}' is not closed")
    return "\n".join(out)


# -- files ----------------------------------------------------------------------------------------


def expected_files(root: Path, routes: Sequence[Route]) -> dict[Path, str]:
    """Relative path -> the content it must have. A marked file that does not exist is skipped."""
    files = {API_DOC: render_api(routes)}
    documents = load_results(root)
    for relative in BLOCK_DOCS:
        path = root / relative
        if path.is_file():
            files[relative] = replace_blocks(
                path.read_text(encoding="utf-8"), lambda name: render_block(name, documents)
            )
    return files


def sync(root: Path, routes: Sequence[Route], *, check: bool) -> list[str]:
    """Write the generated files, or with `check` only compare. Returns those that differed."""
    changed: list[str] = []
    for relative, content in expected_files(root, routes).items():
        path = root / relative
        if path.is_file() and path.read_text(encoding="utf-8") == content:
            continue
        changed.append(relative.as_posix())
        if not check:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="\n")
    return changed
