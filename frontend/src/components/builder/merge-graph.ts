/**
 * A recommendation's graph applied to a canvas that has nodes. Pure, so that the dialog shows
 * what a choice gives before it is made.
 */
import { edgeId, toFlow } from "@/components/builder/graph-adapter";
import type { BuilderEdge, BuilderNode } from "@/components/builder/types";
import type { PipelineRules } from "@/lib/api/types";
import { connectionProblem } from "@/lib/connection-rules";
import type { PipelineGraph } from "@/lib/pipeline-graph";
import {
  addTechnique,
  MAX_TECHNIQUES,
  setPrimaryTechnique,
  techniqueList,
  withoutExcluded,
  type Config,
} from "@/lib/technique-ops";

/** A recommended config over the one a node has, keeping the technique list's rules. */
function mergeConfig(type: string, own: Config, incoming: Config): Config {
  let next: Config = { ...own };
  const primary = incoming.primary as string | undefined;
  if (primary !== undefined && own.techniques !== undefined) {
    const context = { defaultPrimary: primary, reranker: type === "reranker" };
    const { rows } = techniqueList(next, context);
    if (!rows.some((row) => row.id === primary)) {
      // A full list gives up its last row, so that the primary is always in it.
      next = { ...next, techniques: rows.slice(0, MAX_TECHNIQUES - 1) };
      next = addTechnique(next, primary, context);
    }
    next = setPrimaryTechnique(next, primary, context);
  } else if (primary !== undefined && primary !== own.primary) {
    // Another reranker: its model and parameters were the old one's.
    if ("model" in next && type === "reranker") delete next.model;
    if ("parameters" in next) delete next.parameters;
  }
  // The strategy of one side may exclude the rewrite of the other.
  return withoutExcluded({ ...next, ...incoming });
}

/**
 * The incoming settings go onto the first node of their type, and the types the canvas lacks are
 * added. A new reranker goes between the retriever its settings were merged onto and what that
 * retriever feeds; a new generator goes behind that retriever's reranker.
 */
export function mergeInto(
  canvas: { nodes: readonly BuilderNode[]; edges: readonly BuilderEdge[] },
  graph: PipelineGraph,
  rules: PipelineRules,
): { nodes: BuilderNode[]; edges: BuilderEdge[] } {
  const incoming = toFlow(graph);
  const nodes = [...canvas.nodes];
  let edges = [...canvas.edges];
  const ids = new Map<string, string>();
  const added = new Set<string>();
  const mapped = new Map<string, string>(); // type -> the node the settings went to
  for (const node of incoming.nodes) {
    const type = node.type as string;
    const at = nodes.findIndex((n) => n.type === type);
    if (at < 0) {
      const free = !nodes.some((n) => n.id === node.id);
      const id = free ? node.id : crypto.randomUUID();
      ids.set(node.id, id);
      mapped.set(type, id);
      added.add(id);
      nodes.push({ ...node, id });
      continue;
    }
    const own = nodes[at];
    ids.set(node.id, own.id);
    mapped.set(type, own.id);
    // Which documents are read is the canvas's choice.
    if (type === "source") continue;
    nodes[at] = {
      ...own,
      data: {
        ...own.data,
        config: mergeConfig(
          type,
          own.data.config ?? {},
          node.data.config ?? {},
        ),
      },
    };
  }

  const kinds = nodes.map((n) => ({ id: n.id, type: n.type as string }));
  const typeOf = new Map(kinds.map((n) => [n.id, n.type]));
  const edge = (source: string, target: string): BuilderEdge => ({
    id: edgeId(source, target),
    source,
    target,
  });
  const fits = (among: BuilderEdge[], source: string, target: string) =>
    !connectionProblem(rules, kinds, among, { source, target });
  const connect = (source: string, target: string) => {
    if (fits(edges, source, target)) {
      edges = [...edges, edge(source, target)];
    }
  };
  const retriever = mapped.get("retriever");
  const reranker = mapped.get("reranker");
  const generator = mapped.get("generator");
  // The last two places of the chain are wired after the rest.
  const late = new Set(
    [reranker, generator].filter((id) => id !== undefined && added.has(id)),
  );

  for (const wanted of incoming.edges) {
    const source = ids.get(wanted.source) as string;
    const target = ids.get(wanted.target) as string;
    if (late.has(source) || late.has(target)) continue;
    if (!fits(edges, source, target) && added.has(source)) {
      // The new node goes between the target and what fed both it and the new node.
      const fed = new Set(
        edges.filter((e) => e.target === source).map((e) => e.source),
      );
      const around = edges.filter(
        (e) => !(e.target === target && fed.has(e.source)),
      );
      if (around.length < edges.length && fits(around, source, target)) {
        edges = around;
      }
    }
    connect(source, target);
  }
  if (retriever && reranker && added.has(reranker)) {
    const answered = edges.filter(
      (e) => e.source === retriever && typeOf.get(e.target) === "generator",
    );
    edges = edges.filter((e) => !answered.includes(e));
    connect(retriever, reranker);
    for (const { target } of answered) connect(reranker, target);
    if (answered.length === 0 && generator && !added.has(generator)) {
      connect(reranker, generator);
    }
  }
  if (retriever && generator && added.has(generator)) {
    const between = kinds.find(
      (n) =>
        n.type === "reranker" &&
        edges.some((e) => e.source === retriever && e.target === n.id),
    );
    connect(between?.id ?? retriever, generator);
  }
  return { nodes, edges };
}

/** The graph to put in the canvas's place: its Source settings stay. */
export function replacementFor(
  nodes: readonly BuilderNode[],
  graph: PipelineGraph,
): PipelineGraph {
  const own = nodes.find((n) => n.type === "source")?.data.config;
  if (!own) return graph;
  return {
    ...graph,
    nodes: graph.nodes.map((n) =>
      n.type === "source" ? { ...n, config: structuredClone(own) } : n,
    ) as PipelineGraph["nodes"],
  };
}
