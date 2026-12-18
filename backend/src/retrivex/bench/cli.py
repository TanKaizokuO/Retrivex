"""`retrivex bench`: run benchmark sweeps from the command line (offline by default)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

import typer

from retrivex.bench.config import SweepError

app = typer.Typer(help="Benchmark harness.", no_args_is_help=True)

DEFAULT_CORPUS = Path("samples/corpus")
DEFAULT_GOLDEN = Path("samples/golden/acme.jsonl")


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
