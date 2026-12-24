"""The committed result documents as `GET /bench/report` serves them (X-BEN-03/04/05).

Pure: reads `<root>/*/results.json` and `<root>/heldout_comparison.json` and reshapes them. No
figure is computed here that a document does not hold, apart from sums of question counts and the
`too_few_misses` mark of the report (`report.MIN_MISSED_ITEMS`). A document that cannot be read or
does not fit is named in `unreadable` (directory or file name only) and the rest is served.
"""

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from retrivex.bench import report
from retrivex.rerank import registry as rerank_registry
from retrivex.rerank.base import RerankerError
from retrivex.retrieval import registry as retrieval_registry
from retrivex.retrieval.base import RetrievalError
from retrivex.schemas.bench_report import (
    BenchAbArm,
    BenchAbSide,
    BenchCalibrationOut,
    BenchChoiceOut,
    BenchContextualOut,
    BenchGoldenCounts,
    BenchGroupResult,
    BenchGroupRow,
    BenchHoldoutArm,
    BenchHoldoutComparisonOut,
    BenchHoldoutDifference,
    BenchHoldoutGroup,
    BenchParityOut,
    BenchParityRow,
    BenchReportOut,
    BenchSweepOut,
)
from retrivex.schemas.evaluations import BenchConfigSummary

RESULTS_FILE = "results.json"
COMPARISON_FILE = "heldout_comparison.json"
HOLDOUT_PREFIX = "heldout"
_COUNT_KEYS = ("total", "answerable", "unanswerable", "curated", "synthetic")
# What a document of another shape raises while it is read into the schemas.
_MISFIT = (AttributeError, IndexError, KeyError, StopIteration, TypeError, ValueError)


def _asks_llm(spec: Any) -> bool:
    """Whether a reranker specification (`{name|method, parameters}`, or a nested one given as a
    name) calls the language model, itself or through the rerankers inside it."""
    if isinstance(spec, str):
        spec = {"method": spec}
    name = spec.get("method") or spec.get("name")
    parameters = spec.get("parameters") or {}
    if not name or name == "none":
        return False
    try:
        info = rerank_registry.get_info(name)
    except RerankerError:
        return False
    if info.name == "cascade":
        stages = parameters.get("stages")  # without stages the default cascade ends on the LLM
        return stages is None or any(_asks_llm(stage) for stage in stages)
    inner = parameters.get("base") or parameters.get("pre_reranker")
    return info.needs == "llm" or (inner is not None and _asks_llm(inner))


def stub_llm(config: Mapping[str, Any], llm_provider: str | None) -> bool:
    """Whether the stub language model took part in ranking a cell of a result document.

    The providers recorded with the cell decide. A document written before they were recorded is
    read from the cell's specification and the document's language model."""
    scored_by = config.get("scored_by")
    if scored_by is not None:
        return "fake" in scored_by
    if llm_provider != "fake":
        return False
    retriever = (config.get("retriever") or {}).get("name")
    if retriever:
        try:
            if retrieval_registry.get_info(retriever).needs_llm:
                return True
        except RetrievalError:
            pass
    return _asks_llm(config.get("reranker") or {})


def _refuse_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


def _read(path: Path) -> dict[str, Any] | None:
    """The JSON object in `path`, or None when there is none."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"), parse_constant=_refuse_constant)
    except (OSError, ValueError, RecursionError):
        return None
    return document if isinstance(document, dict) else None


def load_committed(root: Path) -> list[dict[str, Any]]:
    """`{source, document}` per result directory one level under `root`, plus one for the held-out
    comparison when it is there. `document` is None for a file that cannot be read."""
    loaded = [
        {"source": path.parent.name, "document": _read(path)}
        for path in sorted(root.glob(f"*/{RESULTS_FILE}"))
    ]
    comparison = root / COMPARISON_FILE
    if comparison.exists():
        loaded.append({"source": COMPARISON_FILE, "document": _read(comparison)})
    return loaded


def _counts(counts: list[Mapping[str, Any]]) -> BenchGoldenCounts:
    return BenchGoldenCounts(**{key: sum(int(c[key]) for c in counts) for key in _COUNT_KEYS})


def _provenance(source: str, document: Mapping[str, Any]) -> dict[str, Any]:
    env = document["environment"]
    embedder, provider = report._embedder(document)
    counts = env.get("golden_counts")
    return {
        "source": source,
        "embedder": embedder,
        "embedding_provider": provider,
        "llm_provider": env.get("llm_provider"),
        "label_source": env["label_source"],
        "generated_at": env["generated_at"],
        "git_sha": env.get("git_sha"),
        "in_sample": env.get("in_sample"),
        "golden_counts": None if counts is None else _counts([counts]),
    }


def _sweep(source: str, document: Mapping[str, Any]) -> BenchSweepOut:
    configs: list[Mapping[str, Any]] = document["configs"]
    return BenchSweepOut(
        **_provenance(source, document),
        name=document["name"],
        cells=len(configs),
        failed_cells=sum(1 for c in configs if c["status"] != "ok"),
        configs=[
            BenchConfigSummary(
                id=c["id"],
                label=c["label"],
                status=c["status"],
                metrics=c.get("metrics") or {},
                latency_ms=c.get("latency_ms") or {},
                cost=c.get("cost") or {},
                stub_llm=stub_llm(c, document["environment"].get("llm_provider")),
            )
            for c in configs
        ],
    )


def _choice(key: str, summary: Mapping[str, Any]) -> BenchChoiceOut:
    return BenchChoiceOut.model_validate(
        {
            "key": key,
            "groups": summary["groups"],
            "top1": summary["top1"],
            "top3": summary["top3"],
            "mean_regret": summary["mean_regret"],
            "max_regret": summary["max_regret"],
        }
    )


def _choices(headline: Mapping[str, Any]) -> list[BenchChoiceOut]:
    """The four ways of choosing a configuration. A random cell is an expectation over the grid,
    so it has no worst case."""
    nearest = headline["summary"]
    random = BenchChoiceOut(
        key="random",
        groups=nearest["groups"],
        top1=nearest["expected_top1_by_chance"],
        top3=nearest["expected_top3_by_chance"],
        mean_regret=nearest["mean_regret_of_grid"],
        max_regret=None,
    )
    return [
        _choice("recommended", headline["recommended_summary"]),
        _choice("nearest", nearest),
        random,
        _choice("default", headline["default_summary"]),
    ]


def _result(result: Mapping[str, Any] | None) -> BenchGroupResult | None:
    if result is None:
        return None
    return BenchGroupResult.model_validate({k: result[k] for k in BenchGroupResult.model_fields})


def _group(group: Mapping[str, Any], headline: Mapping[str, Any]) -> BenchGroupRow:
    """One group of a calibration, without its `cells` array."""
    results = headline["groups"][group["group"]]
    recommended = group.get("recommended_cell") or {}
    return BenchGroupRow(
        group=group["group"],
        documents=len(group["documents"]),
        answerable=group["golden_counts"]["answerable"],
        recommended_label=recommended.get("label"),
        recommended=_result(results["recommended_result"]),
        nearest_label=group["mapped"]["label"],
        nearest_exact=group["mapped"]["exact"],
        nearest=_result(results["result"]),
        default=_result(results["default_result"]),
    )


def _calibration(source: str, document: Mapping[str, Any]) -> BenchCalibrationOut:
    headline = document["headline"]
    provenance = _provenance(source, document)
    provenance["golden_counts"] = _counts([g["golden_counts"] for g in document["groups"]])
    return BenchCalibrationOut(
        **provenance,
        rules_revision=report._revision(document),
        excluded_rerankers=headline["excluded_rerankers"],
        cells=headline["cells"],
        choices=_choices(headline),
        groups=[_group(g, headline) for g in document["groups"]],
    )


def _ab_side(side: Mapping[str, Any]) -> BenchAbSide:
    return BenchAbSide(
        failure_rate_at_20=side["failure_rate@20"],
        missed_items_at_20=side["missed_items@20"],
        recall_at_5=side["recall@5"],
        mrr_at_10=side["mrr@10"],
    )


def _contextual(source: str, document: Mapping[str, Any]) -> BenchContextualOut:
    comparison = document["comparison"]
    return BenchContextualOut(
        **_provenance(source, document),
        metric=comparison["metric"],
        context_sources=comparison["context_sources"],
        min_missed_items=report.MIN_MISSED_ITEMS,
        arms=[
            BenchAbArm(
                retriever=a["retriever"],
                reranker=a["reranker"],
                items=a["items"],
                baseline=_ab_side(a["baseline"]),
                contextual=_ab_side(a["contextual"]),
                relative_reduction=a["relative_reduction"],
                too_few_misses=a["baseline"]["missed_items@20"] < report.MIN_MISSED_ITEMS,
            )
            for a in comparison["arms"]
        ],
    )


def _parity(source: str, document: Mapping[str, Any]) -> BenchParityOut:
    return BenchParityOut(
        **_provenance(source, document),
        chunks=document["chunks"],
        questions=document["questions"],
        top_k=document["top_k"],
        alpha=document["alpha"],
        rows=[
            BenchParityRow(
                retriever=retriever,
                backend=backend,
                mrr_at_10=scores["mrr@10"],
                recall_at_10=scores["recall@10"],
                hit_at_10=scores["hit@10"],
            )
            for retriever, backends in document["results"].items()
            for backend, scores in backends.items()
        ],
    )


def _comparison(source: str, document: Mapping[str, Any]) -> BenchHoldoutComparisonOut:
    revisions = document["rules_revision"]
    return BenchHoldoutComparisonOut(
        source=source,
        metric=document["metric"],
        embedding_model=document["embedding_model"],
        rules_commit=document["rules_commit"],
        rules_revision=revisions["r4"],
        previous_rules_revision=revisions["r3"],
        group_count=document["group_count"],
        groups_recommending_default=document["groups_recommending_default"],
        headline_cells=document["headline_cells"],
        excluded=len(document["exclusions"]),
        arms=[
            BenchHoldoutArm.model_validate(
                {"key": key, **{k: arm[k] for k in BenchHoldoutArm.model_fields if k != "key"}}
            )
            for key, arm in document["arms"].items()
        ],
        differences=[
            BenchHoldoutDifference.model_validate(
                {
                    "against": against,
                    "groups": d["n"],
                    "mean": d["mean"],
                    "interval_groups": d["interval_groups"],
                    "interval_questions": d["interval_questions"],
                    "won": d["won"],
                    "tied": d["tied"],
                    "lost": d["lost"],
                    "too_few_groups": d["too_few_groups"],
                    "verdict": d["verdict"],
                }
            )
            for against, d in document["differences"].items()
        ],
        groups=[
            BenchHoldoutGroup(
                group=g["group"],
                questions=g["questions"],
                documents=g["documents"],
                r4_is_default=g["r4_is_default"],
                recommended=g["recommendations"]["r4"],
                previous=g["recommendations"]["r3"],
                r4=g["arms"].get("r4", {}).get("mrr"),
                r3=g["arms"].get("r3", {}).get("mrr"),
                default=g["arms"].get("default", {}).get("mrr"),
                random=g["arms"].get("random", {}).get("mrr"),
                best=(g.get("best") or {}).get("mrr"),
            )
            for g in document["groups"]
        ],
    )


def _kind(source: str, document: Mapping[str, Any]) -> str:
    """Which list of the report `document` belongs in. A held-out calibration never counts as an
    in-sample one."""
    kind = document.get("kind")
    if kind == "calibration":
        held_out = (
            source.startswith(HOLDOUT_PREFIX)
            or document.get("environment", {}).get("in_sample") is False
        )
        return "holdout" if held_out else "calibrations"
    if kind is None and "configs" in document:
        return "sweeps"
    return {
        "contextual_ab": "contextual",
        "backend_parity": "parity",
        "heldout_comparison": "holdout_comparison",
    }[str(kind)]


_READERS: dict[str, Callable[[str, Mapping[str, Any]], Any]] = {
    "sweeps": _sweep,
    "calibrations": _calibration,
    "holdout": _calibration,
    "contextual": _contextual,
    "parity": _parity,
    "holdout_comparison": _comparison,
}


def build_report(documents: list[dict[str, Any]]) -> dict[str, Any]:
    """The fields of `BenchReportOut`: the newest document per kind, embedder and rules revision
    (`report._current`, which also puts real embedders before `retrivex`)."""
    read: dict[str, list[tuple[dict[str, Any], Any]]] = {kind: [] for kind in _READERS}
    unreadable: list[str] = []
    for entry in documents:
        source, document = entry["source"], entry["document"]
        try:
            if document is None:
                raise ValueError("unreadable")
            kind = _kind(source, document)
            read[kind].append((document, _READERS[kind](source, document)))
        except _MISFIT:
            unreadable.append(source)
    result: dict[str, Any] = {"unreadable": unreadable}
    for kind, pairs in read.items():
        if kind == "holdout_comparison":
            result[kind] = pairs[0][1] if pairs else None
            continue
        entries = {id(document): out for document, out in pairs}
        result[kind] = [entries[id(d)] for d in report._current([d for d, _ in pairs])]
    return BenchReportOut.model_validate(result).model_dump()
