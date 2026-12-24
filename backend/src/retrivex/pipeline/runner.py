"""Run a validated pipeline graph: one task per ready node, a failed branch does not stop its
siblings, every state change is saved (F-PIP-01, F-PIP-10).

What a node does is the caller's `execute`; where states go is the caller's `RunStore`. A node
starts when its own parent ends, not when a whole wave does. A node error marks the node `failed`
and its descendants `skipped`; `JobCancelledError`, `CancelledError` and a failing `save` are not
node errors: the running nodes are cancelled and awaited, then the error propagates.

No FastAPI or database sessions here.
"""

import asyncio
import copy
import logging
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from retrivex.chunking.base import ChunkingError
from retrivex.errors import AppError
from retrivex.ingest.extraction import sanitize_text
from retrivex.jobs.worker import JobCancelledError
from retrivex.pipeline.schema import Node, PipelineGraph
from retrivex.rerank.base import RerankerError
from retrivex.retrieval.base import RetrievalError
from retrivex.safe_errors import describe_database_error, is_database_error

logger = logging.getLogger(__name__)

MODEL_LIMIT = 5  # nodes of `LIMITED_TYPES` running at once, per run
LIMITED_TYPES = frozenset({"embedder", "retriever", "reranker", "generator"})
MAX_ERROR_CHARS = 500
ENDED = ("completed", "failed", "skipped")

NodeStatus = Literal["pending", "running", "completed", "failed", "skipped"]


@dataclass
class NodeResult:
    """What a node gives: `output` for people, `value` for its children and `checkpoint` (JSON)
    from which `value` can be rebuilt. `cost_usd` None means unknown, not free."""

    output: dict[str, Any]
    value: Any = None
    checkpoint: dict[str, Any] | None = None
    provider: str | None = None
    model: str | None = None
    cost_usd: float | None = 0.0


@dataclass
class NodeState:
    """One entry of `pipeline_runs.node_states`; `NodeState(**stored)` reads one back."""

    type: str
    status: NodeStatus = "pending"
    started_at: str | None = None  # ISO 8601, UTC
    ms: int | None = None
    error: dict[str, str] | None = None  # {code, message}
    blocked_by: str | None = None  # the failed ancestor of a skipped node
    reused: bool = False
    provider: str | None = None
    model: str | None = None
    cost_usd: float | None = 0.0  # None: unknown (a failed node may have paid for a call)
    output: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RunContext:
    """What every node of a run can read. `values` holds the `NodeResult.value` of each completed
    node; a resume fills in those of the nodes it does not run again. `locks` are for the nodes to
    share: two that would pay for the same work take turns."""

    query: str | None
    project_id: uuid.UUID
    owner_id: uuid.UUID
    graph: PipelineGraph
    values: dict[str, Any] = field(default_factory=dict)
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)

    def parent_id(self, node_id: str) -> str | None:
        """The node that feeds `node_id` (a valid graph has at most one), or None."""
        return next((e.source for e in self.graph.edges if e.target == node_id), None)

    def parent_value(self, node_id: str) -> Any:
        parent = self.parent_id(node_id)
        if parent is None:
            raise KeyError(f"node {node_id!r} has no input")
        return self.values[parent]


class RunStore(Protocol):
    async def save(
        self,
        states: Mapping[str, NodeState],
        node_id: str,
        checkpoint: dict[str, Any] | None,
    ) -> None:
        """Persist all states. `node_id` is the node that just changed; `checkpoint` is its
        checkpoint when it has just completed, else None. Calls never overlap."""
        ...


Execute = Callable[[Node, RunContext], Awaitable[NodeResult]]


def node_error(exc: BaseException) -> dict[str, str]:
    """`{code, message}` of a node failure, safe to store and to show: no database values, and
    no text of an error nobody wrote for users."""
    if isinstance(exc, AppError):
        code = str(exc.details.get("reason") or exc.code.value.lower())
        message = exc.message
    elif isinstance(exc, RetrievalError | RerankerError):
        code, message = exc.reason, exc.message
    elif isinstance(exc, ChunkingError):
        code, message = "chunking_failed", str(exc)
    elif is_database_error(exc):
        code, message = "database_error", describe_database_error(exc)
    else:
        code, message = "internal_error", type(exc).__name__
    return {"code": code, "message": sanitize_text(message)[:MAX_ERROR_CHARS]}


def _now() -> str:
    return datetime.now(UTC).isoformat()


async def run_graph(
    graph: PipelineGraph,
    ctx: RunContext,
    execute: Execute,
    store: RunStore,
    *,
    only: Collection[str] | None = None,
    done: Mapping[str, NodeState] | None = None,
    check: Callable[[], Awaitable[None]],
    poll_seconds: float,
    model_limit: int = MODEL_LIMIT,
) -> dict[str, NodeState]:
    """Run the nodes of `graph` and return the state of each, in graph order.

    `only` limits the run to these nodes; it must hold the parents of each of them (those in
    `done` excepted). `done` are completed nodes of an earlier attempt: they keep their state,
    marked `reused`, and are not executed; their values must already be in `ctx.values`. `check`
    is called at most once per `poll_seconds` and raises to stop the run.
    """
    done = done or {}
    nodes = {n.id: n for n in graph.nodes if only is None or n.id in only}
    parents: dict[str, list[str]] = {i: [] for i in nodes}
    children: dict[str, list[str]] = {i: [] for i in nodes}
    for edge in graph.edges:
        if edge.target not in nodes:
            continue
        if edge.source not in nodes:
            if edge.target in done:
                continue
            raise ValueError(f"`only` leaves out the input of node {edge.target!r}")
        parents[edge.target].append(edge.source)
        children[edge.source].append(edge.target)

    states: dict[str, NodeState] = {}
    for node_id, node in nodes.items():
        if node_id in done:
            states[node_id] = copy.deepcopy(done[node_id])
            states[node_id].reused = True
        else:
            states[node_id] = NodeState(type=node.type)

    lock = asyncio.Lock()  # a state change and its save are one step
    limit = asyncio.Semaphore(model_limit)

    async def start(node_id: str) -> float:
        async with lock:
            states[node_id].status = "running"
            states[node_id].started_at = _now()
            await store.save(states, node_id, None)
        return asyncio.get_running_loop().time()

    def elapsed(since: float) -> int:
        return int((asyncio.get_running_loop().time() - since) * 1000)

    def block_descendants(failed: str) -> None:
        stack = list(children[failed])
        while stack:
            node_id = stack.pop()
            state = states[node_id]
            if state.status == "pending":
                state.status, state.blocked_by = "skipped", failed
                stack.extend(children[node_id])

    async def run_node(node: Node) -> None:
        began = await start(node.id)
        try:
            result = await execute(node, ctx)
        except (JobCancelledError, asyncio.CancelledError):
            raise
        except Exception as exc:  # a node's code is arbitrary; its failure is recorded on it
            error = node_error(exc)
            logger.warning(
                "pipeline node failed",
                extra={
                    "node_id": node.id,
                    "node_type": node.type,
                    "code": error["code"],
                    "error_type": type(exc).__name__,
                },
            )
            async with lock:
                state = states[node.id]
                state.status, state.error, state.ms = "failed", error, elapsed(began)
                state.cost_usd = None
                block_descendants(node.id)
                await store.save(states, node.id, None)
            return
        async with lock:
            state = states[node.id]
            state.status, state.ms = "completed", elapsed(began)
            state.output = result.output
            state.provider, state.model = result.provider, result.model
            state.cost_usd = result.cost_usd
            ctx.values[node.id] = result.value
            await store.save(states, node.id, result.checkpoint)

    async def guarded(node: Node) -> None:
        if node.type in LIMITED_TYPES:
            async with limit:  # `pending` until a slot is free
                await run_node(node)
        else:
            await run_node(node)

    loop = asyncio.get_running_loop()
    checked = float("-inf")
    tasks: dict[str, asyncio.Task[None]] = {}
    started: set[str] = set()
    try:
        while True:
            if loop.time() - checked >= poll_seconds:
                await check()
                checked = loop.time()
            for node_id, node in nodes.items():
                if (
                    node_id not in started
                    and states[node_id].status == "pending"
                    and all(states[p].status == "completed" for p in parents[node_id])
                ):
                    started.add(node_id)
                    tasks[node_id] = asyncio.create_task(guarded(node))
            if not tasks:
                break
            finished, _ = await asyncio.wait(
                tasks.values(), timeout=poll_seconds, return_when=asyncio.FIRST_COMPLETED
            )
            for node_id in [i for i, task in tasks.items() if task in finished]:
                tasks.pop(node_id).result()  # raises what is not a node error
    finally:
        if tasks:
            for task in tasks.values():
                task.cancel()
            await asyncio.wait(tasks.values())
            for task in tasks.values():
                if not task.cancelled():
                    task.exception()  # retrieved, so it is not reported as never read
    if any(state.status not in ENDED for state in states.values()):
        raise ValueError("the graph has a cycle")
    return states
