"use client";

import "@xyflow/react/dist/style.css";

import {
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type AriaLabelConfig,
  type FinalConnectionState,
  type NodeTypes,
  type Viewport,
} from "@xyflow/react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useStore } from "zustand";

import { useBuilder } from "@/components/builder/context";
import { DRAG_TYPE } from "@/components/builder/drag";
import { groupColor, nodeTitles } from "@/components/builder/node-info";
import { PipelineNode } from "@/components/builder/pipeline-node";
import type {
  BuilderEdge,
  BuilderNode,
  NodeType,
} from "@/components/builder/types";
import {
  addProblem,
  connectionProblem,
  refusedEdges,
} from "@/lib/connection-rules";

/** The size a node has before it is measured. */
const NODE = { width: 240, height: 130 };

const NODE_TYPES: NodeTypes = {
  source: PipelineNode,
  chunker: PipelineNode,
  embedder: PipelineNode,
  vector_store: PipelineNode,
  retriever: PipelineNode,
  reranker: PipelineNode,
  generator: PipelineNode,
};

const ARIA: Partial<AriaLabelConfig> = {
  "node.a11yDescription.default":
    "Press Enter or Space to select, then the arrow keys to move it. Press Delete to remove it.",
  "edge.a11yDescription.default":
    "Press Enter or Space to select. Press Delete to disconnect.",
};

// React Flow's own colours, from this app's tokens; its stylesheet reads these variables.
const THEME = [
  "[--xy-background-color:var(--sunken)]",
  "[--xy-background-pattern-color:var(--border)]",
  "[--xy-edge-stroke:var(--border-strong)]",
  "[--xy-edge-stroke-selected:var(--accent)]",
  "[--xy-edge-stroke-width:2]",
  "[--xy-connectionline-stroke:var(--accent)]",
  "[--xy-connectionline-stroke-width:2]",
  "[--xy-handle-background-color:var(--surface)]",
  "[--xy-handle-border-color:var(--fg)]",
  "[--xy-controls-button-background-color:var(--surface)]",
  "[--xy-controls-button-background-color-hover:var(--sunken)]",
  "[--xy-controls-button-color:var(--fg)]",
  "[--xy-controls-button-color-hover:var(--fg)]",
  "[--xy-controls-button-border-color:var(--border)]",
  "[--xy-minimap-background-color:var(--surface)]",
  "[--xy-minimap-mask-background-color:color-mix(in_srgb,var(--fg)_12%,transparent)]",
  "[--xy-attribution-background-color:var(--surface)]",
  // An edge's first path is its line. (A class with `__` in it cannot be written here.)
  "[&_g:focus-visible>path:first-of-type]:stroke-[4px]!",
  "[&_g.selected>path:first-of-type]:stroke-[4px]!",
].join(" ");

/** The id of the node an element belongs to. */
function nodeAt(element: Element | null): string | null {
  return (
    element?.closest(".react-flow__node")?.getAttribute("data-id") ?? null
  );
}

function Flow() {
  const { store, rules } = useBuilder();
  const id = useStore(store, (s) => s.pipelineId);
  const nodes = useStore(store, (s) => s.nodes);
  const edges = useStore(store, (s) => s.edges);
  const lastAdded = useStore(store, (s) => s.lastAdded);
  // What names and rules depend on: not positions, so that a drag does not redo the edges.
  const kinds = useStore(store, (s) =>
    s.nodes
      .map((n) => `${n.id}\n${n.type}\n${n.data.label ?? ""}`)
      .join("\n"),
  );
  const { screenToFlowPosition, setCenter, getViewport, setViewport } =
    useReactFlow();
  const wrapper = useRef<HTMLDivElement>(null);
  // Where the user was looking. A page hidden and shown again would otherwise lose it.
  const view = useRef<Viewport | null>(null);

  const shownEdges = useMemo(() => {
    const all = store.getState().nodes;
    const titles = nodeTitles(all, rules);
    const refused = refusedEdges(
      rules,
      all.map((n) => ({ id: n.id, type: n.type as string })),
      edges,
    );
    return edges.map((edge): BuilderEdge => {
      const name = `Connection from ${titles.get(edge.source) ?? edge.source} to ${titles.get(edge.target) ?? edge.target}`;
      return refused.has(edge.id)
        ? {
            ...edge,
            ariaLabel: `${name}, not allowed`,
            style: { stroke: "var(--danger)", strokeWidth: 3 },
          }
        : { ...edge, ariaLabel: name };
    });
    // `kinds` stands for the nodes read above.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [edges, kinds, rules, store]);

  // A node's accessible name, kept on a copy that changes only when the node or its name does.
  const [named] = useState(() => new WeakMap<BuilderNode, BuilderNode>());
  const shownNodes = useMemo(() => {
    const titles = nodeTitles(nodes, rules);
    return nodes.map((node) => {
      const ariaLabel = `${titles.get(node.id)} node`;
      let copy = named.get(node);
      if (copy?.ariaLabel !== ariaLabel) {
        copy = { ...node, ariaLabel };
        named.set(node, copy);
      }
      return copy;
    });
  }, [nodes, rules, named]);

  // Runs on the first show, when there is nothing to restore, and on every later one.
  useEffect(() => {
    const saved = view.current;
    if (!saved) return;
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => void setViewport(saved));
    });
    return () => cancelAnimationFrame(frame);
  }, [setViewport]);

  // Brings a node added from the palette into view, at the zoom the user chose.
  useEffect(() => {
    const all = store.getState().nodes;
    const node = all.find((n) => n.id === lastAdded);
    const box = wrapper.current?.getBoundingClientRect();
    if (!node || !box?.width) return;
    const { x, y, zoom } = getViewport();
    const left = node.position.x * zoom + x;
    const top = node.position.y * zoom + y;
    const inside =
      left >= 0 &&
      top >= 0 &&
      left + NODE.width * zoom <= box.width &&
      top + NODE.height * zoom <= box.height;
    if (all.length > 1 && inside) return;
    void setCenter(
      node.position.x + NODE.width / 2,
      node.position.y + NODE.height / 2,
      { zoom },
    );
  }, [lastAdded, store, getViewport, setCenter]);

  /** An attempt that ended on a node without an edge being made: connect if legal, else say why. */
  const attempt = useCallback(
    (from: string, fromType: "source" | "target", other: string) => {
      const [source, target] =
        fromType === "source" ? [from, other] : [other, from];
      store.getState().connect(rules, source, target);
    },
    [rules, store],
  );
  const released = useCallback(
    (event: MouseEvent | TouchEvent, state: FinalConnectionState) => {
      if (state.isValid || !state.fromNode || !state.fromHandle) return;
      const point = "changedTouches" in event ? event.changedTouches[0] : event;
      const other =
        state.toNode?.id ??
        nodeAt(document.elementFromPoint(point.clientX, point.clientY));
      if (other) attempt(state.fromNode.id, state.fromHandle.type, other);
    },
    [attempt],
  );
  // Click one handle, then another: React Flow says nothing of a refusal, so it is worked out here.
  const clicked = useRef<{ node: string; type: "source" | "target" } | null>(
    null,
  );

  return (
    <div
      ref={wrapper}
      className={`h-full w-full ${THEME}`}
      onDragOver={(event) => {
        if (!event.dataTransfer.types.includes(DRAG_TYPE)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "copy";
      }}
      onDrop={(event) => {
        const type = event.dataTransfer.getData(DRAG_TYPE) as NodeType;
        if (!rules.node_types.some((t) => t.type === type)) return;
        event.preventDefault();
        const state = store.getState();
        const problem = addProblem(rules, state.nodes, type);
        if (problem) return state.setNotice(problem);
        state.addNode(
          type,
          crypto.randomUUID(),
          screenToFlowPosition({ x: event.clientX, y: event.clientY }),
        );
      }}
    >
      <ReactFlow<BuilderNode, BuilderEdge>
        // Its element ids come from this; hidden builders of other pipelines stay in the page.
        id={`builder-${id}`}
        aria-label="Pipeline canvas"
        nodes={shownNodes}
        edges={shownEdges}
        nodeTypes={NODE_TYPES}
        onNodesChange={(changes) => {
          const state = store.getState();
          state.applyNodes(changes.applyTo(state.nodes));
        }}
        onEdgesChange={(changes) => {
          const state = store.getState();
          state.applyEdges(changes.applyTo(state.edges));
        }}
        onConnect={({ source, target }) => {
          clicked.current = null;
          store.getState().connect(rules, source, target);
        }}
        isValidConnection={({ source, target }) => {
          const state = store.getState();
          return (
            connectionProblem(
              rules,
              state.nodes.map((n) => ({ id: n.id, type: n.type as string })),
              state.edges,
              { source, target },
            ) === null
          );
        }}
        onConnectEnd={released}
        onClickConnectStart={(_, { nodeId, handleType }) => {
          clicked.current =
            nodeId && handleType ? { node: nodeId, type: handleType } : null;
        }}
        onClickConnectEnd={(event) => {
          const from = clicked.current;
          const other = nodeAt(event.target as Element);
          clicked.current = null;
          if (from && other) attempt(from.node, from.type, other);
        }}
        onNodeDragStart={() => store.getState().beginMove()}
        onNodeDragStop={() => store.getState().moveEnd()}
        // The builder has its own keys, so that they act on the store and never in a field.
        deleteKeyCode={null}
        selectionKeyCode={null}
        multiSelectionKeyCode={null}
        panActivationKeyCode={null}
        zoomActivationKeyCode={null}
        defaultEdgeOptions={{ animated: true }}
        ariaLabelConfig={ARIA}
        onMoveEnd={(_, next) => {
          view.current = next;
        }}
        fitView
        fitViewOptions={{ maxZoom: 1, padding: 0.15 }}
        minZoom={0.2}
        maxZoom={2}
      >
        <Background variant={BackgroundVariant.Lines} gap={24} />
        <Controls showInteractive={false} />
        <MiniMap<BuilderNode>
          className="max-sm:hidden!"
          pannable
          zoomable
          ariaLabel="Overview of the canvas"
          nodeColor={(node) => groupColor(rules, node.type as string)}
        />
      </ReactFlow>
    </div>
  );
}

export function Canvas() {
  return (
    <ReactFlowProvider>
      <Flow />
    </ReactFlowProvider>
  );
}
