"""Ensemble retrieval: reciprocal rank fusion over child strategies (F-RET-11).

RRF score of a chunk = sum over the child lists of `1 / (k + rank)` with `rank` 1-based, which is
the spec's `1 / (k + rank0 + 1)`. Identity is always the chunk id (a stable key, never a per-process
hash of the text). The children run **sequentially** against the one backend (and so one database
session); concurrent children on a shared session are unsafe (spec F-RET-11).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import replace

from retrivex.retrieval.base import (
    MAX_TOP_K,
    RetrievalError,
    RetrievalRequest,
    RetrievalResult,
    RetrievedChunk,
    SearchBackend,
)

DEFAULT_CHILDREN: tuple[str, ...] = ("semantic", "keyword")
MAX_CHILDREN = 6


def rrf_fuse(
    lists: Sequence[Sequence[RetrievedChunk]],
    *,
    k: int,
    top_k: int,
    stage: str,
    labels: Sequence[str] | None = None,
) -> list[RetrievedChunk]:
    """Fuse ranked lists by chunk id. Each fused chunk is the copy from the list that ranked it
    best; `score` is the RRF score, `scores` has `rrf` and `rank:<label>` (1-based) per list."""
    names = list(labels) if labels is not None else [str(i) for i in range(len(lists))]
    totals: dict[uuid.UUID, float] = {}
    best: dict[uuid.UUID, tuple[int, RetrievedChunk]] = {}
    ranks: dict[uuid.UUID, dict[str, float]] = {}
    for name, hits in zip(names, lists, strict=True):
        for position, hit in enumerate(hits, start=1):
            totals[hit.chunk_id] = totals.get(hit.chunk_id, 0.0) + 1.0 / (k + position)
            ranks.setdefault(hit.chunk_id, {})[f"rank:{name}"] = float(position)
            if hit.chunk_id not in best or position < best[hit.chunk_id][0]:
                best[hit.chunk_id] = (position, hit)
    order = sorted(totals, key=lambda cid: (-totals[cid], best[cid][1].tie_key))[:top_k]
    return [
        best[cid][1].with_(
            score=totals[cid],
            scores={"rrf": totals[cid], **ranks[cid]},
            rank=i,
            stage=stage,
            vector=None,
        )
        for i, cid in enumerate(order, start=1)
    ]


def resolve_children(request: RetrievalRequest) -> tuple[str, ...]:
    """The child strategy names (aliases resolved), validated: known, available, no LLM, no
    nesting, 1-6 of them, no duplicates."""
    from retrivex.retrieval import registry

    names = request.children if request.children else DEFAULT_CHILDREN
    if not 1 <= len(names) <= MAX_CHILDREN:
        raise RetrievalError(
            "invalid_ensemble_children", f"an ensemble needs 1-{MAX_CHILDREN} child strategies"
        )
    resolved: list[str] = []
    for name in names:
        info = registry.get_info(name)
        registry.get_strategy(info.name)  # raises strategy_unavailable
        if info.name == "ensemble" or info.needs_llm:
            raise RetrievalError(
                "invalid_ensemble_child",
                f"'{info.name}' cannot be an ensemble child",
                strategy=info.name,
            )
        if info.name not in resolved:
            resolved.append(info.name)
    return tuple(resolved)


async def ensemble(backend: SearchBackend, request: RetrievalRequest) -> RetrievalResult:
    """RRF (k = `rrf_k`, default 60) over the child strategies, run one after the other."""
    from retrivex.retrieval import registry

    children = resolve_children(request)
    pool = min(MAX_TOP_K, max(request.top_k, request.fetch_k))
    child_request = replace(request, top_k=pool)
    lists: list[list[RetrievedChunk]] = []
    notes: list[str] = []
    legs: list[str] = []
    degraded = False
    for name in children:
        result = await registry.get_strategy(name)(backend, child_request)
        lists.append(result.chunks)
        legs.extend(leg for leg in result.legs if leg not in legs)
        if result.status == "degraded":
            degraded = True
            notes.extend(f"{name}: {note}" for note in result.notes)
    fused = rrf_fuse(lists, k=request.rrf_k, top_k=request.top_k, stage="ensemble", labels=children)
    return RetrievalResult(
        fused,
        "ensemble",
        "degraded" if degraded else "ok",
        tuple(notes),
        tuple(legs),
    )
