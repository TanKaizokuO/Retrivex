/**
 * The only place in the frontend that builds a pipeline graph. It has the ids, positions and
 * edges of the backend's `pipeline/build.py`. A config holds only what was chosen: the API fills
 * in every default, so none is repeated here. Pure.
 */
import type { PipelineChoices } from "@/lib/api/types";
import type { components } from "@/lib/api/schema";

type Schemas = components["schemas"];

/** The config of each node type, as the API stores it. */
export interface NodeConfigs {
  source: Schemas["SourceConfig"];
  chunker: Schemas["ChunkerConfig"];
  embedder: Schemas["EmbedderConfig"];
  vector_store: Schemas["VectorStoreConfig"];
  retriever: Schemas["RetrieverConfig"];
  reranker: Schemas["RerankerConfig"];
  generator: Schemas["GeneratorConfig"];
}

export type NodeType = keyof NodeConfigs;

export type PipelineNode = {
  [T in NodeType]: {
    id: string;
    type: T;
    label?: string | null;
    position: Schemas["Position"];
    config: Partial<NodeConfigs[T]>;
  };
}[NodeType];

export type PipelineEdge = Pick<Schemas["Edge"], "source" | "target">;
export type PipelineSettings = Partial<Schemas["PipelineSettings"]>;
export type PipelineOrigin = Schemas["Origin"];

export interface PipelineGraph {
  nodes: PipelineNode[];
  edges: PipelineEdge[];
  settings: PipelineSettings;
}

/** A missing config is the defaults. `reranker: null` leaves the reranker node out. */
export interface LinearGraphInput {
  source?: Partial<NodeConfigs["source"]>;
  chunker?: Partial<NodeConfigs["chunker"]>;
  embedder?: Partial<NodeConfigs["embedder"]>;
  retriever?: Partial<NodeConfigs["retriever"]>;
  reranker?: Partial<NodeConfigs["reranker"]> | null;
  generator?: Partial<NodeConfigs["generator"]>;
  settings?: PipelineSettings;
}

/** The order data flows through a linear pipeline. */
export const LINEAR_ORDER: readonly NodeType[] = [
  "source",
  "chunker",
  "embedder",
  "vector_store",
  "retriever",
  "reranker",
  "generator",
];

const X_STEP = 260;

/**
 * Source to generator in one line: 7 nodes, or 6 with `reranker: null`. The default reranker is
 * not advice: pass `null` unless a reranker was chosen.
 */
export function buildLinearGraph(input: LinearGraphInput = {}): PipelineGraph {
  const types = LINEAR_ORDER.filter(
    (type) => type !== "reranker" || input.reranker !== null,
  );
  const nodes = types.map((type, index) => ({
    id: `${type}-1`,
    type,
    position: { x: X_STEP * index, y: 0 },
    config: structuredClone(
      type === "vector_store" ? {} : (input[type] ?? {}),
    ),
  })) as PipelineNode[];
  return {
    nodes,
    edges: nodes.slice(1).map((node, index) => ({
      source: nodes[index].id,
      target: node.id,
    })),
    settings: structuredClone(input.settings ?? {}),
  };
}

/** The graph of a recommendation's picks (`analysis_result.choices`). */
export function graphFromChoices(
  choices: PipelineChoices,
  origin: PipelineOrigin,
): PipelineGraph {
  const { chunking, retrieval, reranking } = choices;
  return buildLinearGraph({
    chunker: {
      primary: chunking.method,
      chunk_size: chunking.chunk_size,
      overlap: chunking.overlap,
    },
    embedder: { model: choices.embedding_model },
    retriever: {
      primary: retrieval.strategy,
      augmentation: retrieval.augmentation,
    },
    reranker: reranking && {
      primary: reranking.method,
      parameters: reranking.parameters,
    },
    settings: { origin },
  });
}
