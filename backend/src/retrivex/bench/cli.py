"""`retrivex bench`: run benchmark sweeps from the command line (offline by default)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated, Any

import typer

from retrivex.bench.config import SweepError

app = typer.Typer(help="Benchmark harness.", no_args_is_help=True)

DEFAULT_CORPUS = Path("samples/corpus")
DEFAULT_GOLDEN = Path("samples/golden/acme.jsonl")
DEFAULT_REPORT = Path("docs/benchmark-report.md")


def _resolve(path: Path) -> Path:
    """A relative path is tried as given, then from the repository root (so `retrivex bench run`
    works from `backend/` with the default `samples/...` paths)."""
    if path.is_absolute() or path.exists():
        return path
    root = Path(__file__).resolve().parents[4]
    return root / path if (root / path).exists() else path


@app.command("run")
def run_command(
    sweep: Annotated[Path, typer.Option("--sweep", help="Sweep spec (JSON).")] = Path(
        "bench/sweeps/default.json"
    ),
    out: Annotated[Path, typer.Option("--out", help="Output directory.")] = Path(
        "bench/results/default"
    ),
    corpus: Annotated[Path, typer.Option("--corpus", help="Corpus directory.")] = DEFAULT_CORPUS,
    golden: Annotated[Path, typer.Option("--golden", help="Golden JSONL file.")] = DEFAULT_GOLDEN,
    cache_dir: Annotated[
        Path | None,
        typer.Option("--cache-dir", help="Embedding cache (default: <out>/../.cache)."),
    ] = None,
    llm: Annotated[
        str, typer.Option("--llm", help="LLM for LLM rerankers: fake (offline) or auto (settings).")
    ] = "fake",
    quiet: Annotated[bool, typer.Option("--quiet", help="No progress lines.")] = False,
) -> None:
    """Run a sweep and write results.json and results.md into --out."""
    from retrivex.bench import report
    from retrivex.bench.config import load_sweep
    from retrivex.bench.golden import GoldenError, load_corpus, load_golden
    from retrivex.bench.sweep import EmbeddingCache, SweepProgress, prepare_items, run_sweep
    from retrivex.config import get_settings
    from retrivex.providers.llm.base import get_llm
    from retrivex.providers.llm.fake import FakeLLM

    if llm not in ("fake", "auto"):
        typer.echo("error: --llm must be 'fake' or 'auto'", err=True)
        raise typer.Exit(code=2)
    try:
        sweep_path, corpus_dir, golden_path = _resolve(sweep), _resolve(corpus), _resolve(golden)
        for label, path in (("corpus", corpus_dir), ("golden set", golden_path)):
            if not path.exists():
                raise SweepError(f"{label} not found: {path}")
        spec = load_sweep(sweep_path)
        docs = load_corpus(corpus_dir)
        items = load_golden(golden_path)
        settings = get_settings()
        model = FakeLLM() if llm == "fake" else get_llm(settings)
        selected, resolved = prepare_items(spec, docs, items)
        cache = EmbeddingCache(cache_dir if cache_dir is not None else out.parent / ".cache")

        def progress(p: SweepProgress) -> None:
            if not quiet:
                typer.echo(f"[{p.done}/{p.total}] {p.label}", err=True)

        run = asyncio.run(
            run_sweep(
                spec,
                selected,
                resolved,
                settings=settings,
                llm=model,
                cache=cache,
                progress=progress,
            )
        )
    except (SweepError, GoldenError, OSError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    document = report.build_document(run, corpus=corpus_dir.name, golden=golden_path.name)
    json_path, md_path = report.write_report(document, out)
    failed = sum(1 for c in run.configs if c.status != "ok")
    typer.echo(f"wrote {json_path} and {md_path} ({len(run.configs)} cells, {failed} failed)")
    if failed:
        raise typer.Exit(code=1)


def _resolve_output(path: Path) -> Path:
    """Where a generated file goes: a relative path whose directory only exists at the repository
    root is written there (so `--report docs/...` works from `backend/`)."""
    if path.is_absolute() or path.parent.is_dir():
        return path
    root = Path(__file__).resolve().parents[4]
    return root / path if (root / path).parent.is_dir() else path


def _check_embedder(embedder: str) -> None:
    """Only the offline hash or a local model that can run here: never a hosted one."""
    from retrivex.providers.embeddings import catalogue

    spec = catalogue.find_spec(embedder)
    if spec is None or spec.provider not in ("retrivex", "local"):
        raise SweepError(f"--embedder must be a hash or local model, not '{embedder[:60]}'")
    if spec.provider == "local" and not catalogue.sentence_transformers_installed():
        raise SweepError(f"'{embedder}' needs the `local` extra (uv sync --extra local)")


def _load_results(root: Path) -> list[dict[str, Any]]:
    """Every calibration and A/B result directory under `root`."""
    import json

    from retrivex.bench import report

    paths = [
        p
        for pattern in ("calibration*", "contextual_ab*")
        for p in root.glob(f"{pattern}/{report.RESULTS_JSON}")
    ]
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(paths)]


def _p22_run(
    kind: str,
    embedder: str | None,
    sweep: Path,
    out: Path | None,
    corpus: Path,
    golden: Path,
    cache_dir: Path | None,
    report_path: Path,
    quiet: bool,
) -> dict[str, Any]:
    """Run `calibrate` or `ab`, write its results and regenerate the benchmark report."""
    import json

    from retrivex.bench import calibrate, report
    from retrivex.bench.config import load_sweep
    from retrivex.bench.golden import GoldenError, load_corpus, load_golden
    from retrivex.bench.sweep import EmbeddingCache, SweepProgress, prepare_items
    from retrivex.recommend import confidence

    def progress(p: SweepProgress) -> None:
        if not quiet:
            typer.echo(f"[{p.done}/{p.total}] {p.label}", err=True)

    try:
        sweep_path, corpus_dir, golden_path = _resolve(sweep), _resolve(corpus), _resolve(golden)
        for label, path in (("corpus", corpus_dir), ("golden set", golden_path)):
            if not path.exists():
                raise SweepError(f"{label} not found: {path}")
        spec = load_sweep(sweep_path)
        if embedder is not None:
            _check_embedder(embedder)
            spec = spec.model_copy(update={"embedding_models": [embedder]})
        if out is None:
            model = spec.embedding_models[0]
            out = Path("bench/results") / (
                confidence.calibration_dir_name(model)
                if kind == "calibration"
                else kind + confidence.embedder_suffix(model)
            )
            out = _resolve_output(out)
        docs = load_corpus(corpus_dir)
        items = load_golden(golden_path)
        prepare_items(spec, docs, items)  # fail on a bad golden set before any work
        run = calibrate.run_calibration if kind == "calibration" else calibrate.run_ab
        document = asyncio.run(
            run(
                spec,
                docs,
                items,
                corpus=corpus_dir.name,
                golden=golden_path.name,
                cache=EmbeddingCache(cache_dir if cache_dir is not None else out.parent / ".cache"),
                progress=progress,
            )
        )
        out.mkdir(parents=True, exist_ok=True)
        (out / report.RESULTS_JSON).write_text(
            json.dumps(document, indent=2) + "\n", encoding="utf-8"
        )
        markdown = (
            calibrate.render_calibration(document)
            if kind == "calibration"
            else report.render_markdown(document)
            + "\n## Contextual A/B\n\n"
            + "\n".join(report.ab_tables(document))
            + "\n"
        )
        (out / report.RESULTS_MD).write_text(markdown, encoding="utf-8")

        # The report covers every result directory beside this one.
        results = _load_results(out.parent)
        calibrations = [
            d | {"headline": calibrate.headline_view(d)}
            for d in results
            if d["kind"] == "calibration"
        ]
        abs_ = [d for d in results if d["kind"] == "contextual_ab"]
        target = _resolve_output(report_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(report.render_benchmark_report(calibrations, abs_), encoding="utf-8")
    except (SweepError, GoldenError, OSError, ValueError, KeyError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"wrote {out / report.RESULTS_JSON}, {out / report.RESULTS_MD} and {target}")
    return document


CorpusOption = Annotated[Path, typer.Option("--corpus", help="Corpus directory.")]
GoldenOption = Annotated[Path, typer.Option("--golden", help="Golden JSONL file.")]
CacheOption = Annotated[
    Path | None, typer.Option("--cache-dir", help="Embedding cache (default: <out>/../.cache).")
]
EmbedderOption = Annotated[
    str | None,
    typer.Option(
        "--embedder",
        help="Hash or local embedding model (default: the sweep's, the offline hash).",
    ),
]
OutOption = Annotated[
    Path | None,
    typer.Option("--out", help="Output directory (default: named after the embedder)."),
]
ReportOption = Annotated[Path, typer.Option("--report", help="Benchmark report to regenerate.")]
QuietOption = Annotated[bool, typer.Option("--quiet", help="No progress lines.")]


@app.command("calibrate")
def calibrate_command(
    out: OutOption = None,
    embedder: EmbedderOption = None,
    sweep: Annotated[Path, typer.Option("--sweep", help="Sweep grid (JSON).")] = Path(
        "bench/sweeps/default.json"
    ),
    corpus: CorpusOption = DEFAULT_CORPUS,
    golden: GoldenOption = DEFAULT_GOLDEN,
    cache_dir: CacheOption = None,
    report_path: ReportOption = DEFAULT_REPORT,
    quiet: QuietOption = False,
) -> None:
    """Measure the rule recommendation of each corpus group against the sweep grid."""
    document = _p22_run(
        "calibration", embedder, sweep, out, corpus, golden, cache_dir, report_path, quiet
    )
    view = document["headline"]
    s = view["recommended_summary"] or view["summary"]
    typer.echo(
        f"headline (no stub reranker): best config in {s['top1']}/{s['groups']} groups, top-3 in "
        f"{s['top3']}/{s['groups']}, mean regret {s['mean_regret']:.3f} (random "
        f"{s['mean_regret_of_grid']:.3f})"
    )


@app.command("ab")
def ab_command(
    out: OutOption = None,
    embedder: EmbedderOption = None,
    sweep: Annotated[Path, typer.Option("--sweep", help="A/B sweep (JSON).")] = Path(
        "bench/sweeps/contextual_ab.json"
    ),
    corpus: CorpusOption = DEFAULT_CORPUS,
    golden: GoldenOption = DEFAULT_GOLDEN,
    cache_dir: CacheOption = None,
    report_path: ReportOption = DEFAULT_REPORT,
    quiet: QuietOption = False,
) -> None:
    """Contextual against plain recursive chunking on failure rate@20."""
    _p22_run("contextual_ab", embedder, sweep, out, corpus, golden, cache_dir, report_path, quiet)
