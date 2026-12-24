"""Cascade reranker (F-RRK-13): each stage reranks and keeps a fixed number of documents.

Default: `bm25` keeps 20, then `llm_pointwise` keeps 5 (the plan's offline-first default instead of
the spec's FlashRank + cross-encoder). A stage that cannot run is not skipped silently: it is
recorded as `skipped` with its error, its input is only truncated to `keep` (no scores invented) and
the result is `partial`. If no stage could run the cascade fails.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass

from retrivex.providers.errors import ProviderError, ProviderUnavailable
from retrivex.rerank.base import (
    Reranker,
    RerankerError,
    RerankerFailed,
    RerankerUnavailable,
    RerankResult,
    RerankUsage,
    StageReport,
    check_top_k,
    model_calls,
)
from retrivex.retrieval.base import RetrievedChunk


@dataclass(frozen=True)
class CascadeStage:
    """`reranker` is None when it could not be built; `build_error` then says why."""

    method: str
    keep: int
    reranker: Reranker | None
    build_error: str | None = None


class CascadeReranker:
    name = "cascade"

    def __init__(self, stages: Sequence[CascadeStage]) -> None:
        if not stages:
            raise ValueError("a cascade needs at least one stage")
        self._stages = tuple(stages)

    def model_calls(self, candidates: int) -> int:
        total = 0
        for stage in self._stages:
            total += model_calls(stage.reranker, candidates)
            candidates = min(candidates, stage.keep or candidates)
        return total

    async def rerank(self, query: str, items: Sequence[RetrievedChunk], top_k: int) -> RerankResult:
        check_top_k(top_k)
        current = list(items)
        reports: list[StageReport] = []
        usage = RerankUsage()
        last: RerankResult | None = None
        for stage in self._stages:
            before = len(current)
            error = stage.build_error
            if stage.reranker is not None:
                try:
                    result = await stage.reranker.rerank(query, current, stage.keep)
                except (RerankerUnavailable, RerankerFailed) as exc:
                    error = f"{exc.reason}: {exc.message}"
                except ProviderUnavailable as exc:
                    error = f"{exc.reason}: {exc.message}"
                except ProviderError as exc:
                    error = f"{exc.reason}: {exc.message}"
                except RerankerError:
                    raise
                else:
                    # A stage with nothing to rank by leaves an earlier stage's scores in charge.
                    if last is None or result.status != "degraded":
                        last = result
                    usage.merge(result.usage)
                    current = result.items
                    reports.append(
                        StageReport(
                            method=stage.method,
                            keep=stage.keep,
                            status=result.status,
                            implementation=result.implementation,
                            input_count=before,
                            output_count=len(current),
                            error=result.error,
                        )
                    )
                    continue
            current = current[: stage.keep]
            reports.append(
                StageReport(
                    method=stage.method,
                    keep=stage.keep,
                    status="skipped",
                    implementation="none",
                    input_count=before,
                    output_count=len(current),
                    error=error,
                )
            )
        if last is None:
            raise RerankerFailed(
                "No cascade stage could run",
                cause="all_stages_skipped",
                stages=[dataclasses.asdict(r) for r in reports],
            )
        skipped = [r for r in reports if r.status == "skipped"]
        degraded = skipped or [r for r in reports if r.status != "ok"]
        final = current[:top_k]
        ranked = [c.with_(rank=i) for i, c in enumerate(final, start=1)]
        return RerankResult(
            items=ranked,
            implementation="cascade(" + " > ".join(r.implementation for r in reports) + ")",
            score_kind=last.score_kind,
            status="partial" if degraded else "ok",
            error=(
                f"{len(skipped)} stage(s) skipped"
                if skipped
                else (degraded[0].error if degraded else None)
            ),
            provider=last.provider,
            model=last.model,
            unscored_ids=last.unscored_ids & {c.chunk_id for c in ranked},
            stages=tuple(reports),
            usage=usage,
        )
