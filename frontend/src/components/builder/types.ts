/**
 * The builder's own shapes. A node's type and settings come from the API's schema; what React Flow
 * adds (measured size, selection, drag) is never saved.
 */
import type { Edge, Node } from "@xyflow/react";

import type { NodeType, PipelineSettings } from "@/lib/pipeline-graph";

export type { NodeConfigs, NodeType } from "@/lib/pipeline-graph";

export type BuilderNodeData = {
  /** As stored, with every key, known to this UI or not. Missing when the stored node had none. */
  config?: Record<string, unknown>;
  label?: string | null;
};

export type BuilderNode = Node<BuilderNodeData, NodeType>;

/** `wireId` is the stored edge's own id; an edge is identified by its two ends. */
export type BuilderEdge = Edge<{ wireId?: string | null }>;

/** What a run says of one node. Never saved, never part of the undo history. */
export interface NodeRunState {
  status: "pending" | "running" | "completed" | "error" | "not_run";
  message?: string;
  ms?: number | null;
}

/** A graph as the API sends it: `config` and `position` may be missing. */
export interface WireGraph {
  nodes: readonly {
    id: string;
    type: NodeType;
    label?: string | null;
    position?: { x: number; y: number };
    config?: object;
  }[];
  edges: readonly {
    id?: string | null;
    source: string;
    target: string;
  }[];
}

/** What a builder starts from; a `PipelineOut` fits. */
export interface BuilderSource extends WireGraph {
  id: string;
  name: string;
  project_id?: string | null;
  version?: number;
  updated_at?: string;
  settings?: PipelineSettings;
}
