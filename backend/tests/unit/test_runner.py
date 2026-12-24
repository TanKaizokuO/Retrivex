"""The pipeline graph runner with fake executors and an in-memory store.

covers: F-PIP-01, F-PIP-10
"""

import asyncio
import copy
import itertools
import uuid
from collections.abc import Mapping
from typing import Any

import pytest

from retrivex.chunking.base import ChunkingError
from retrivex.errors import AppError, ErrorCode
from retrivex.jobs.worker import JobCancelledError
from retrivex.pipeline.build import linear_graph
from retrivex.pipeline.runner import (
    NodeResult,
    NodeState,
    RunContext,
    node_error,
    run_graph,
)
from retrivex.pipeline.schema import Node, PipelineGraph
from retrivex.rerank.base import RerankerFailed
from retrivex.retrieval.base import RetrievalError

POLL = 0.01
# source > chunker > two branches of embedder > retriever > generator
BRANCHES = [
    ("source", "chunker"),
    ("chunker", "embedder-a"),
    ("embedder-a", "retriever-a"),
    ("retriever-a", "generator-a"),
    ("chunker", "embedder-b"),
    ("embedder-b", "retriever-b"),
    ("retriever-b", "generator-b"),
]
BRANCH_A = {"embedder-a", "retriever-a", "generator-a"}
BRANCH_B = {"embedder-b", "retriever-b", "generator-b"}


def graph_of(edges: list[tuple[str, str]]) -> PipelineGraph:
    ids = list(dict.fromkeys(i for edge in edges for i in edge))
    return PipelineGraph.model_validate(
        {
            "nodes": [{"id": i, "type": i.split("-")[0]} for i in ids],
            "edges": [{"source": a, "target": b} for a, b in edges],
        }
    )


def context(graph: PipelineGraph) -> RunContext:
    return RunContext(query="q", project_id=uuid.uuid4(), owner_id=uuid.uuid4(), graph=graph)


class MemoryStore:
    def __init__(self) -> None:
        self.saves: list[tuple[str, dict[str, NodeState], dict[str, Any] | None]] = []
        self.active = 0

    async def save(
        self,
        states: Mapping[str, NodeState],
        node_id: str,
        checkpoint: dict[str, Any] | None,
    ) -> None:
        self.active += 1
        assert self.active == 1, "two saves overlap"
        await asyncio.sleep(0)
        self.saves.append((node_id, copy.deepcopy(dict(states)), checkpoint))
        self.active -= 1


async def never_cancelled() -> None:
    return None


async def run(
    graph: PipelineGraph,
    execute: Any,
    *,
    ctx: RunContext | None = None,
    store: MemoryStore | None = None,
    **kwargs: Any,
) -> dict[str, NodeState]:
    kwargs.setdefault("check", never_cancelled)
    async with asyncio.timeout(5):  # a runner that stalls fails the test, not the suite
        return await run_graph(
            graph,
            ctx or context(graph),
            execute,
            store or MemoryStore(),
            poll_seconds=POLL,
            **kwargs,
        )


def ok(node: Node) -> NodeResult:
    return NodeResult(output={"id": node.id}, value=f"value of {node.id}", checkpoint={"v": 1})


def statuses(states: Mapping[str, NodeState]) -> dict[str, str]:
    return {node_id: state.status for node_id, state in states.items()}


async def test_a_linear_graph_runs_in_order_and_passes_values_down() -> None:
    graph = linear_graph()
    ran: list[str] = []
    seen: dict[str, Any] = {}

    async def execute(node: Node, ctx: RunContext) -> NodeResult:
        ran.append(node.id)
        if node.type != "source":
            seen[node.id] = ctx.parent_value(node.id)
        return NodeResult(
            output={"n": 1},
            value=f"value of {node.id}",
            checkpoint={"of": node.id},
            provider="p",
            model="m",
            cost_usd=None if node.type == "generator" else 0.25,
        )

    ctx, store = context(graph), MemoryStore()
    states = await run(graph, execute, ctx=ctx, store=store)

    ids = [n.id for n in graph.nodes]
    assert ran == ids and list(states) == ids
    assert seen["retriever-1"] == "value of vector_store-1"
    assert set(statuses(states).values()) == {"completed"}
    generator = states["generator-1"]
    assert generator.cost_usd is None and states["source-1"].cost_usd == 0.25
    assert (generator.provider, generator.model, generator.output) == ("p", "m", {"n": 1})
    assert generator.started_at and generator.ms is not None and not generator.reused
    assert NodeState(**generator.as_dict()) == generator
    # One save when a node starts and one when it ends, the second with its checkpoint.
    assert [node_id for node_id, _, _ in store.saves] == [i for i in ids for _ in range(2)]
    assert [c for _, _, c in store.saves] == [c for i in ids for c in (None, {"of": i})]
    assert store.saves[0][1]["generator-1"].status == "pending"


async def test_a_fast_branch_finishes_while_a_slow_sibling_still_runs_its_first_node() -> None:
    graph = graph_of(BRANCHES)
    release = asyncio.Event()

    async def execute(node: Node, ctx: RunContext) -> NodeResult:
        if node.id == "embedder-b":
            await release.wait()  # set only by the end of the other branch
        if node.id == "generator-a":
            release.set()
        return ok(node)

    states = await run(graph, execute)
    assert set(statuses(states).values()) == {"completed"}


async def test_no_more_than_five_model_nodes_run_at_once() -> None:
    generators = [f"generator-{n}" for n in range(10)]
    graph = graph_of(
        [("source", "chunker"), ("chunker", "embedder"), ("embedder", "retriever")]
        + [("retriever", g) for g in generators]
    )
    running: set[str] = set()
    peak = 0

    async def execute(node: Node, ctx: RunContext) -> NodeResult:
        nonlocal peak
        running.add(node.id)
        peak = max(peak, len(running))
        await asyncio.sleep(POLL * 2)
        running.discard(node.id)
        return ok(node)

    store = MemoryStore()
    states = await run(graph, execute, store=store)
    assert peak == 5
    assert set(statuses(states).values()) == {"completed"}
    # A node waiting for a slot is still `pending`, not `running`.
    for _, saved, _ in store.saves:
        assert sum(saved[g].status == "running" for g in generators) <= 5


async def test_a_failure_skips_only_its_descendants_and_siblings_complete() -> None:
    graph = graph_of(BRANCHES)

    async def execute(node: Node, ctx: RunContext) -> NodeResult:
        if node.id == "embedder-a":
            raise RerankerFailed("it broke", cause="test")
        return ok(node)

    ctx = context(graph)
    states = await run(graph, execute, ctx=ctx)

    failed = states["embedder-a"]
    assert failed.status == "failed" and failed.cost_usd is None and failed.output is None
    assert failed.error == {"code": "reranker_failed", "message": "it broke"}
    for node_id in ("retriever-a", "generator-a"):
        assert (states[node_id].status, states[node_id].blocked_by) == ("skipped", "embedder-a")
        assert states[node_id].started_at is None
    assert all(states[i].status == "completed" for i in BRANCH_B)
    assert "embedder-a" not in ctx.values and "generator-b" in ctx.values


async def test_done_nodes_are_not_executed_and_are_marked_reused() -> None:
    graph = graph_of(BRANCHES)
    ran: list[str] = []

    async def execute(node: Node, ctx: RunContext) -> NodeResult:
        ran.append(node.id)
        if node.id == "embedder-a":
            assert ctx.parent_value(node.id) == "stored"
        return ok(node)

    done = {
        i: NodeState(type=i.split("-")[0], status="completed", output={"old": True})
        for i in ["source", "chunker", *BRANCH_B]
    }
    ctx = context(graph)
    ctx.values.update({i: "stored" for i in done})
    states = await run(graph, execute, ctx=ctx, done=done)

    assert set(ran) == BRANCH_A
    assert all(states[i].reused and states[i].output == {"old": True} for i in done)
    assert not done["chunker"].reused  # the caller's states are not changed
    assert not any(states[i].reused for i in BRANCH_A)
    assert set(statuses(states).values()) == {"completed"}


async def test_only_limits_the_run_to_a_node_and_its_ancestors() -> None:
    graph = graph_of(BRANCHES)
    ran: list[str] = []

    async def execute(node: Node, ctx: RunContext) -> NodeResult:
        ran.append(node.id)
        return ok(node)

    wanted = ["source", "chunker", "embedder-a", "retriever-a"]
    states = await run(graph, execute, only=set(wanted))
    assert ran == wanted and list(states) == wanted

    with pytest.raises(ValueError, match="leaves out"):
        await run(graph, execute, only={"retriever-a"})


async def test_cancel_through_check_stops_running_nodes_and_leaves_no_task() -> None:
    graph = graph_of(BRANCHES)
    cancelled: set[str] = set()
    running = asyncio.Event()
    checks: list[float] = []

    async def execute(node: Node, ctx: RunContext) -> NodeResult:
        if node.type != "embedder":
            return ok(node)
        running.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.add(node.id)
            raise
        return ok(node)

    async def check() -> None:
        checks.append(asyncio.get_running_loop().time())
        if running.is_set() and len(checks) > 5:
            raise JobCancelledError("job")

    before = asyncio.all_tasks()
    store = MemoryStore()
    with pytest.raises(JobCancelledError):
        await run(graph, execute, check=check, store=store)

    assert cancelled == {"embedder-a", "embedder-b"}
    assert asyncio.all_tasks() == before
    assert all(b - a >= POLL * 0.9 for a, b in itertools.pairwise(checks))
    assert "failed" not in statuses(store.saves[-1][1]).values()


@pytest.mark.parametrize("error", [JobCancelledError, asyncio.CancelledError])
async def test_cancellation_inside_a_node_is_not_a_node_error(
    error: type[BaseException],
) -> None:
    graph = graph_of(BRANCHES)

    async def execute(node: Node, ctx: RunContext) -> NodeResult:
        if node.id == "embedder-a":
            raise error()
        if node.id == "embedder-b":
            await asyncio.sleep(60)
        return ok(node)

    before = asyncio.all_tasks()
    store = MemoryStore()
    with pytest.raises(error):
        await run(graph, execute, store=store)
    assert asyncio.all_tasks() == before
    assert "failed" not in statuses(store.saves[-1][1]).values()


async def test_cancelling_the_runner_cancels_its_nodes() -> None:
    graph = graph_of(BRANCHES)
    running, cancelled = asyncio.Event(), set()

    async def execute(node: Node, ctx: RunContext) -> NodeResult:
        if node.type == "embedder":
            running.set()
            try:
                await asyncio.sleep(60)
            finally:
                cancelled.add(node.id)
        return ok(node)

    before = asyncio.all_tasks()
    task = asyncio.create_task(run(graph, execute))
    await running.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled == {"embedder-a", "embedder-b"}
    assert asyncio.all_tasks() == before


async def test_a_failing_save_stops_the_run() -> None:
    graph = graph_of(BRANCHES)
    ran: list[str] = []

    class LostLease(MemoryStore):
        async def save(
            self,
            states: Mapping[str, NodeState],
            node_id: str,
            checkpoint: dict[str, Any] | None,
        ) -> None:
            if node_id == "chunker":
                raise JobCancelledError("lease lost")
            await super().save(states, node_id, checkpoint)

    async def execute(node: Node, ctx: RunContext) -> NodeResult:
        ran.append(node.id)
        return ok(node)

    with pytest.raises(JobCancelledError):
        await run(graph, execute, store=LostLease())
    assert ran == ["source"]


async def test_an_unknown_exception_gives_internal_error_without_its_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def execute(node: Node, ctx: RunContext) -> NodeResult:
        if node.id == "chunker-1":
            raise KeyError("/srv/uploads/secret.pdf")
        return ok(node)

    states = await run(linear_graph(), execute)
    assert states["chunker-1"].error == {"code": "internal_error", "message": "KeyError"}
    assert states["generator-1"].blocked_by == "chunker-1"
    assert "secret" not in caplog.text


def test_node_error_codes() -> None:
    capped = AppError(
        ErrorCode.RATE_LIMIT_EXCEEDED, "cap", details={"reason": "daily_model_call_cap"}
    )
    assert node_error(capped) == {"code": "daily_model_call_cap", "message": "cap"}
    assert node_error(AppError(ErrorCode.NOT_FOUND, "gone"))["code"] == "not_found"
    assert node_error(RetrievalError("no_embeddings", "none"))["code"] == "no_embeddings"
    assert node_error(ChunkingError("bad")) == {"code": "chunking_failed", "message": "bad"}
    long = node_error(RetrievalError("x", "a\x00" + "b" * 900))["message"]
    assert len(long) == 500 and "\x00" not in long


def test_node_error_never_quotes_a_database_value() -> None:
    from sqlalchemy.exc import DBAPIError

    exc = DBAPIError("SELECT 1", {"p": "document text"}, Exception("document text"))
    error = node_error(exc)
    assert error["code"] == "database_error" and "document text" not in error["message"]
