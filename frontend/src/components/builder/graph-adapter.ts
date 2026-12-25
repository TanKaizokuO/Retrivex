/**
 * The only file that knows both shapes: the API's graph and React Flow's nodes and edges. A round
 * trip gives back what came in, including config keys this UI does not know. Pure.
 */
import type {
  BuilderEdge,
  BuilderNode,
  WireGraph,
} from "@/components/builder/types";
import type { PipelineEdge, PipelineNode } from "@/lib/pipeline-graph";

/** How far apart nodes without a stored position are laid out. */
export const X_STEP = 260;

export function toFlow(graph: WireGraph): {
  nodes: BuilderNode[];
  edges: BuilderEdge[];
} {
  const nodes = graph.nodes.map((node, index): BuilderNode => {
    const data: BuilderNode["data"] = {};
    if (node.config !== undefined) {
      data.config = node.config as Record<string, unknown>;
    }
    if (node.label !== undefined) data.label = node.label;
    return {
      id: node.id,
      type: node.type,
      position: node.position ?? { x: X_STEP * index, y: 0 },
      data,
    };
  });
  // A stored graph may hold the same pair twice; React Flow needs distinct ids.
  const seen = new Map<string, number>();
  const edges = graph.edges.map((edge): BuilderEdge => {
    const pair = edgeId(edge.source, edge.target);
    const count = (seen.get(pair) ?? 0) + 1;
    seen.set(pair, count);
    return {
      id: count === 1 ? pair : `${pair}#${count}`,
      source: edge.source,
      target: edge.target,
      ...(edge.id !== undefined && { data: { wireId: edge.id } }),
    };
  });
  return { nodes, edges };
}

/** `>` cannot occur in a node id, so two different pairs cannot meet. */
export function edgeId(source: string, target: string): string {
  return `${source}->${target}`;
}

export function toGraph(
  nodes: readonly BuilderNode[],
  edges: readonly BuilderEdge[],
): { nodes: PipelineNode[]; edges: (PipelineEdge & { id?: string | null })[] } {
  return {
    nodes: nodes.map(
      (node) =>
        ({
          id: node.id,
          type: node.type,
          position: { x: node.position.x, y: node.position.y },
          ...(node.data.config !== undefined && { config: node.data.config }),
          ...(node.data.label !== undefined && { label: node.data.label }),
        }) as PipelineNode,
    ),
    edges: edges.map((edge) => ({
      ...(edge.data?.wireId !== undefined && { id: edge.data.wireId }),
      source: edge.source,
      target: edge.target,
    })),
  };
}
