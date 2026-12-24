"""`retrivex bench`: run benchmark sweeps from the command line (offline by default)."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Sequence
from fnmatch import fnmatch
from pathlib import Path
from typing import Annotated, Any

import typer

from retrivex.bench.config import SweepError
from retrivex.bench.golden import CorpusDoc

app = typer.Typer(help="Benchmark harness.", no_args_is_help=True)

DEFAULT_CORPUS = Path("samples/corpus")
DEFAULT_GOLDEN = Path("samples/golden/acme.jsonl")
DEFAULT_REPORT = Path("docs/benchmark-report.md")
HELDOUT_REPORT = Path("docs/heldout-report.md")
DEFAULT_SWEEP = Path("bench/sweeps/default.json")
DEFAULT_AB_SWEEP = Path("bench/sweeps/contextual_ab.json")
# The result directories the report merges.
REPORT_GLOBS = ("default", "calibration*", "contextual_ab*", "parity*")
ROOT = Path(__file__).resolve().parents[4]


def _resolve(path: Path) -> Path:
    """A relative path is tried as given, then from the repository root (so `retrivex bench run`
    works from `backend/` with the default `samples/...` paths)."""
    if path.is_absolute() or path.exists():
        return path
    return ROOT / path if (ROOT / path).exists() else path


def _is_default(path: Path, default: Path) -> bool:
    return _resolve(path).resolve() == (ROOT / default).resolve()


def _require_out(out: Path | None, *inputs: tuple[Path, Path]) -> None:
    """Exit 2, before any work, when an input differs from its default and no `--out` is given:
    the default output directory holds the published results of the default inputs."""
    if out is None and not all(_is_default(path, default) for path, default in inputs):
        typer.echo(
            "error: --out is required with a corpus, golden set or sweep other than the default",
            err=True,
        )
        raise typer.Exit(code=2)


def _hashes(docs: Sequence[CorpusDoc], golden_path: Path) -> tuple[str, str]:
    """(corpus, golden): the corpus by document names and extracted text, the golden file by its
    bytes."""
    corpus = hashlib.sha256()
    for doc in sorted(docs, key=lambda d: d.name):
        for part in (doc.name, doc.text):
            corpus.update(part.encode("utf-8") + b"\0")
    return corpus.hexdigest(), hashlib.sha256(golden_path.read_bytes()).hexdigest()


def _identity(docs: Sequence[CorpusDoc], corpus_dir: Path, golden_path: Path) -> dict[str, Any]:
    """What a result was measured on and how, for its `environment`."""
    from retrivex.bench import report

    corpus_sha, golden_sha = _hashes(docs, golden_path)
    in_sample = _is_default(corpus_dir, DEFAULT_CORPUS) and _is_default(golden_path, DEFAULT_GOLDEN)
    identity = {
        "corpus_sha256": corpus_sha,
        "golden_sha256": golden_sha,
        "in_sample": in_sample,
        "measurement_revision": report.MEASUREMENT_REVISION,
    }
    if not in_sample:  # nothing is known about who wrote its labels
        identity["label_source"] = "not recorded (another corpus)"
    return identity


def _in_report(out: Path) -> bool:
    return any(fnmatch(out.resolve().name, pattern) for pattern in REPORT_GLOBS)


def _result_paths(root: Path) -> list[Path]:
    from retrivex.bench import report

    return sorted(p for g in REPORT_GLOBS for p in root.glob(f"{g}/{report.RESULTS_JSON}"))


def _check_siblings(out: Path, identity: dict[str, Any]) -> None:
    """Refuse to write beside results the report would merge with these although they measured
    something else. A directory the report does not cover is not checked."""
    import json

    from retrivex.bench.golden import load_corpus

    if not _in_report(out):
        return
    keys = ("corpus_sha256", "golden_sha256")
    sample: tuple[str, str] | None = None
    for path in _result_paths(out.resolve().parent):
        if path.parent == out.resolve():
            continue
        env = json.loads(path.read_text(encoding="utf-8")).get("environment", {})
        theirs = tuple(env.get(k) for k in keys)
        if None in theirs:  # written before the hashes: the sample corpus
            sample = sample or _hashes(load_corpus(ROOT / DEFAULT_CORPUS), ROOT / DEFAULT_GOLDEN)
            theirs = sample
        same_revision = env.get("measurement_revision", 1) == identity["measurement_revision"]
        if theirs != tuple(identity[k] for k in keys) or not same_revision:
            raise SweepError(
                f"'{path.parent.name}' beside '{out.name}' was measured on another corpus, golden "
                "set or measurement revision; choose another --out"
            )


@app.command("run")
def run_command(
    sweep: Annotated[Path, typer.Option("--sweep", help="Sweep spec (JSON).")] = DEFAULT_SWEEP,
    out: Annotated[
        Path | None, typer.Option("--out", help="Output directory (default: the published one).")
    ] = None,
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
    from retrivex.bench.golden import GoldenError, check_groups, load_corpus, load_golden
    from retrivex.bench.sweep import EmbeddingCache, SweepProgress, prepare_items, run_sweep
    from retrivex.config import get_settings
    from retrivex.providers.llm.base import get_llm
    from retrivex.providers.llm.fake import FakeLLM

    if llm not in ("fake", "auto"):
        typer.echo("error: --llm must be 'fake' or 'auto'", err=True)
        raise typer.Exit(code=2)
    _require_out(out, (sweep, DEFAULT_SWEEP), (corpus, DEFAULT_CORPUS), (golden, DEFAULT_GOLDEN))
    out = out or Path("bench/results/default")
    try:
        sweep_path, corpus_dir, golden_path = _resolve(sweep), _resolve(corpus), _resolve(golden)
        for label, path in (("corpus", corpus_dir), ("golden set", golden_path)):
            if not path.exists():
                raise SweepError(f"{label} not found: {path}")
        spec = load_sweep(sweep_path)
        docs = load_corpus(corpus_dir)
        items = load_golden(golden_path)
        identity = _identity(docs, corpus_dir, golden_path)
        _check_siblings(out, identity)
        check_groups(docs, items, spec.groups, require_answerable=False)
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
    except (SweepError, GoldenError, OSError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    document = report.build_document(run, corpus=corpus_dir.name, golden=golden_path.name)
    document["environment"].update(identity)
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
    return ROOT / path if (ROOT / path).parent.is_dir() else path


def _check_embedder(embedder: str) -> None:
    """Only the offline hash or a local model that can run here: never a hosted one."""
    from retrivex.providers.embeddings import catalogue

    spec = catalogue.find_spec(embedder)
    if spec is None or spec.provider not in ("retrivex", "local"):
        raise SweepError(f"--embedder must be a hash or local model, not '{embedder[:60]}'")
    if spec.provider == "local" and not catalogue.sentence_transformers_installed():
        raise SweepError(f"'{embedder}' needs the `local` extra (uv sync --extra local)")


def _load_results(root: Path) -> list[dict[str, Any]]:
    """Every default sweep, calibration, A/B and parity result directory under `root`."""
    import json

    return [json.loads(p.read_text(encoding="utf-8")) for p in _result_paths(root)]


def _write_report(results_root: Path, report_path: Path) -> Path | None:
    """Regenerate the benchmark report from every result directory in `results_root`; None, and
    nothing written, when there is none."""
    from retrivex.bench import calibrate, parity, report

    results = _load_results(results_root)
    if not results:
        return None
    calibrations = [
        d | {"headline": calibrate.headline_view(d)}
        for d in results
        if d.get("kind") == "calibration"
    ]
    abs_ = [d for d in results if d.get("kind") == "contextual_ab"]
    parities = sorted(
        (d for d in results if d.get("kind") == parity.KIND),
        key=lambda d: "retrivex-hash-384" in d["environment"]["embedding_providers"],
    )
    sweeps = [d for d in results if "kind" not in d]
    target = _resolve_output(report_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Only the repository's own results link to its held-out report.
    published = results_root.resolve() == (ROOT / "bench" / "results").resolve()
    heldout = HELDOUT_REPORT.name if published and (ROOT / HELDOUT_REPORT).is_file() else None
    target.write_text(
        report.render_benchmark_report(calibrations, abs_, parities, sweeps, heldout=heldout),
        encoding="utf-8",
    )
    return target


def _report_for(out: Path, report_path: Path | None) -> str:
    """Regenerate the report that covers `out` and say what happened. Without `--report`: the
    repository's report for its own results, else `<out>/../benchmark-report.md`, and none for a
    directory the report does not cover."""
    if report_path is None:
        if not _in_report(out):
            return f"no report written ('{out.name}' is not a directory the report covers)"
        published = out.resolve().parent == (ROOT / "bench" / "results").resolve()
        report_path = ROOT / DEFAULT_REPORT if published else out.parent / "benchmark-report.md"
    target = _write_report(out.parent, report_path)
    return f"report {target}" if target else "no report written (no result directory to report on)"


def _load_recommendations(path: Path, embedder: str) -> dict[str, Any]:
    """The `run_calibration` arguments from a file of `scripts/export_recommendations.py`."""
    import json

    data = json.loads(_resolve(path).read_text(encoding="utf-8"))
    if data["embedder"] != embedder:
        raise SweepError(
            f"the recommendations were exported for '{data['embedder'][:60]}', not '{embedder}'"
        )
    return {"recommendations": data["groups"], "rules_revision": int(data["rules_revision"])}


def _p22_run(
    kind: str,
    embedder: str | None,
    sweep: Path,
    out: Path | None,
    corpus: Path,
    golden: Path,
    cache_dir: Path | None,
    report_path: Path | None,
    quiet: bool,
    recommendations: Path | None = None,
) -> dict[str, Any]:
    """Run `calibrate` or `ab`, write its results and regenerate the benchmark report."""
    import json

    from retrivex.bench import calibrate, report
    from retrivex.bench.config import load_sweep
    from retrivex.bench.golden import GoldenError, check_groups, load_corpus, load_golden
    from retrivex.bench.sweep import EmbeddingCache, SweepProgress, prepare_items
    from retrivex.recommend import confidence

    default_sweep = DEFAULT_SWEEP if kind == "calibration" else DEFAULT_AB_SWEEP
    _require_out(out, (sweep, default_sweep), (corpus, DEFAULT_CORPUS), (golden, DEFAULT_GOLDEN))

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
        identity = _identity(docs, corpus_dir, golden_path)
        _check_siblings(out, identity)
        # Fail on a bad golden set before any work.
        check_groups(docs, items, spec.groups, require_answerable=kind == "calibration")
        prepare_items(spec, docs, items)
        run = calibrate.run_calibration if kind == "calibration" else calibrate.run_ab
        supplied: dict[str, Any] = {}
        if recommendations is not None:
            supplied = _load_recommendations(recommendations, spec.embedding_models[0])
        document = asyncio.run(
            run(
                spec,
                docs,
                items,
                corpus=corpus_dir.name,
                golden=golden_path.name,
                cache=EmbeddingCache(cache_dir if cache_dir is not None else out.parent / ".cache"),
                progress=progress,
                **supplied,
            )
        )
        document["environment"].update(identity)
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
        reported = _report_for(out, report_path)
    except (SweepError, GoldenError, OSError, ValueError, KeyError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"wrote {out / report.RESULTS_JSON}, {out / report.RESULTS_MD}; {reported}")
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
ReportOption = Annotated[
    Path | None,
    typer.Option(
        "--report",
        help="Benchmark report to regenerate (default: the one that covers the output).",
    ),
]
QuietOption = Annotated[bool, typer.Option("--quiet", help="No progress lines.")]


@app.command("calibrate")
def calibrate_command(
    out: OutOption = None,
    embedder: EmbedderOption = None,
    sweep: Annotated[Path, typer.Option("--sweep", help="Sweep grid (JSON).")] = DEFAULT_SWEEP,
    corpus: CorpusOption = DEFAULT_CORPUS,
    golden: GoldenOption = DEFAULT_GOLDEN,
    cache_dir: CacheOption = None,
    report_path: ReportOption = None,
    quiet: QuietOption = False,
    recommendations: Annotated[
        Path | None,
        typer.Option(
            "--recommendations",
            help="Measure these exported recommendations instead of asking the rules.",
        ),
    ] = None,
) -> None:
    """Measure the rule recommendation of each corpus group against the sweep grid."""
    if recommendations is not None and out is None:
        typer.echo("error: --out is required with --recommendations", err=True)
        raise typer.Exit(code=2)
    document = _p22_run(
        "calibration",
        embedder,
        sweep,
        out,
        corpus,
        golden,
        cache_dir,
        report_path,
        quiet,
        recommendations,
    )
    from retrivex.bench import report

    view = document["headline"]
    s = view["recommended_summary"] or view["summary"]
    if s is None:
        typer.echo(f"headline (no stub reranker): {report.NO_VERDICT}")
    else:
        typer.echo(
            f"headline (no stub reranker): best config in {s['top1']}/{s['groups']} groups, "
            f"top-3 in {s['top3']}/{s['groups']}, mean regret {s['mean_regret']:.3f} (random "
            f"{s['mean_regret_of_grid']:.3f})"
        )
    if failed := document["failed_cells"]:
        names = "; ".join(f"{c['group']} ({c['scope']}) {c['label']}: {c['error']}" for c in failed)
        typer.echo(f"error: {len(failed)} cell(s) failed: {names}", err=True)
        raise typer.Exit(code=1)


@app.command("ab")
def ab_command(
    out: OutOption = None,
    embedder: EmbedderOption = None,
    sweep: Annotated[Path, typer.Option("--sweep", help="A/B sweep (JSON).")] = DEFAULT_AB_SWEEP,
    corpus: CorpusOption = DEFAULT_CORPUS,
    golden: GoldenOption = DEFAULT_GOLDEN,
    cache_dir: CacheOption = None,
    report_path: ReportOption = None,
    quiet: QuietOption = False,
) -> None:
    """Contextual against plain recursive chunking on failure rate@20."""
    _p22_run("contextual_ab", embedder, sweep, out, corpus, golden, cache_dir, report_path, quiet)


@app.command("heldout-report")
def heldout_report_command(
    r4: Annotated[Path, typer.Option("--r4", help="Calibration of the committed rules.")],
    r3: Annotated[Path, typer.Option("--r3", help="Calibration of the previous rules.")],
    corpus: Annotated[Path, typer.Option("--corpus", help="The corpus both measured.")],
    golden: Annotated[Path, typer.Option("--golden", help="The golden file both measured.")],
    exclusions: Annotated[
        Path, typer.Option("--exclusions", help="JSON list of excluded questions (id, reason).")
    ],
    set_fingerprint: Annotated[
        str, typer.Option("--set-fingerprint", help="SHA-256 of the sealed set.")
    ],
    out: Annotated[Path, typer.Option("--out", help="Directory of heldout_comparison.json.")],
    report_path: Annotated[Path, typer.Option("--report", help="Markdown report to write.")],
    cache_dir: CacheOption = None,
) -> None:
    """Compare the two held-out calibrations and write the comparison and its report."""
    import json

    from retrivex.bench import calibrate, heldout, report
    from retrivex.bench.golden import GoldenError, load_corpus, load_golden
    from retrivex.bench.sweep import EmbeddingCache

    try:
        documents = [
            json.loads((_resolve(d) / report.RESULTS_JSON).read_text(encoding="utf-8"))
            for d in (r4, r3)
        ]
        corpus_dir, golden_path = _resolve(corpus), _resolve(golden)
        docs, items = load_corpus(corpus_dir), load_golden(golden_path)
        corpus_sha, golden_sha = _hashes(docs, golden_path)
        for document in documents:
            env = document["environment"]
            if (env["corpus_sha256"], env["golden_sha256"]) != (corpus_sha, golden_sha):
                raise SweepError("a result was measured on another corpus or golden file")
        excluded = json.loads(_resolve(exclusions).read_text(encoding="utf-8"))
        if {e["id"] for e in excluded} & {i.id for i in items}:
            raise SweepError("an excluded question is still in the golden file")
        model = documents[0]["spec"]["embedding_models"][0]
        _check_embedder(model)
        results = _resolve_output(out)
        cache = EmbeddingCache(
            cache_dir if cache_dir is not None else _resolve(r4).parent / ".cache"
        )
        scores = asyncio.run(
            heldout.score_arms(
                documents[0],
                documents[1],
                docs,
                items,
                cache=cache,
                settings=calibrate.offline_settings(model),
            )
        )
        comparison = heldout.compare(
            documents[0],
            documents[1],
            scores,
            exclusions=excluded,
            set_fingerprint=set_fingerprint,
        )
        results.mkdir(parents=True, exist_ok=True)
        json_path = results / heldout.COMPARISON_JSON
        json_path.write_text(json.dumps(comparison, indent=2) + "\n", encoding="utf-8")
        target = _resolve_output(report_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(heldout.render(comparison), encoding="utf-8")
        if target.resolve() == (ROOT / HELDOUT_REPORT).resolve():  # add its link
            _write_report(ROOT / "bench" / "results", ROOT / DEFAULT_REPORT)
    except (SweepError, GoldenError, OSError, ValueError, KeyError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"wrote {json_path} and {target}")


async def _measure_parity(database_url: str, embedder: str, corpus: Path, golden: Path) -> Any:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from retrivex.bench import calibrate, parity
    from retrivex.bench.golden import load_corpus, load_golden
    from retrivex.providers.embeddings.base import get_embedder

    model = get_embedder(embedder, calibrate.offline_settings(embedder))
    engine = create_async_engine(database_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            try:
                return await parity.run_parity(
                    session,
                    load_corpus(corpus),
                    load_golden(golden),
                    model,
                    corpus=corpus.name,
                    golden=golden.name,
                )
            finally:
                await session.rollback()  # nothing is ever committed
    finally:
        await engine.dispose()


@app.command("parity")
def parity_command(
    out: OutOption = None,
    embedder: EmbedderOption = None,
    database_url: Annotated[
        str | None,
        typer.Option(
            "--database-url",
            help="A migrated database (default: RETRIVEX_TEST_DATABASE_URL, else the app's). "
            "Rows are written in a transaction that is rolled back.",
        ),
    ] = None,
    corpus: CorpusOption = DEFAULT_CORPUS,
    golden: GoldenOption = DEFAULT_GOLDEN,
    report_path: ReportOption = None,
) -> None:
    """Compare Postgres with in-memory keyword and hybrid search on the golden questions."""
    import json

    from sqlalchemy.exc import SQLAlchemyError

    from retrivex.bench import parity, report
    from retrivex.bench.config import DEFAULT_EMBEDDING_MODEL
    from retrivex.bench.golden import GoldenError, load_corpus
    from retrivex.config import get_settings
    from retrivex.recommend import confidence

    _require_out(out, (corpus, DEFAULT_CORPUS), (golden, DEFAULT_GOLDEN))
    settings = get_settings()
    url = database_url or settings.test_database_url or settings.database_url
    model = embedder or DEFAULT_EMBEDDING_MODEL
    try:
        _check_embedder(model)
        if out is None:
            out = _resolve_output(
                Path("bench/results") / ("parity" + confidence.embedder_suffix(model))
            )
        corpus_dir, golden_path = _resolve(corpus), _resolve(golden)
        identity = _identity(load_corpus(corpus_dir), corpus_dir, golden_path)
        _check_siblings(out, identity)
        document = asyncio.run(_measure_parity(url, model, corpus_dir, golden_path))
        document["environment"].update(identity)
        out.mkdir(parents=True, exist_ok=True)
        (out / report.RESULTS_JSON).write_text(
            json.dumps(document, indent=2) + "\n", encoding="utf-8"
        )
        (out / report.RESULTS_MD).write_text(parity.render_parity(document), encoding="utf-8")
        reported = _report_for(out, report_path)
    except SQLAlchemyError as exc:
        typer.echo(f"error: the database could not be used ({type(exc).__name__})", err=True)
        raise typer.Exit(code=1) from exc
    except (SweepError, GoldenError, OSError, ValueError, KeyError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"wrote {out / report.RESULTS_JSON}, {out / report.RESULTS_MD}; {reported}")
