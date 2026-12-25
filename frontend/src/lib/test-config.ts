/**
 * The canvas as the body of `POST /projects/{id}/pipeline-test`, and a plain reading of the
 * scores that come back. Pure.
 *
 * One path is tested: a retriever, the embedder its edges come from, and the reranker and
 * generator they lead to. The test searches the project's stored chunks: chunking is not part of
 * it. Only each node's primary technique is sent.
 */
import type { components } from "@/lib/api/schema";

type Schemas = components["schemas"];
export type TestConfig = Schemas["PipelineConfig"];

export interface TestNode {
  id: string;
  type: string;
  config: Record<string, unknown>;
}

export interface TestGraph {
  nodes: readonly TestNode[];
  edges: readonly { source: string; target: string }[];
}

/** The server's defaults that change what is sent. */
const RERANK_CANDIDATES = 20;
const RERANK_KEPT = 5;
const RETRIEVED = 5;

const RETRIEVAL = [
  "alpha",
  "mmr_lambda",
  "fetch_k",
  "augmentation",
  "variants",
  "children",
  "window",
  "parent_size",
  "rrf_k",
] as const;
const GENERATION = [
  "model",
  "temperature",
  "max_tokens",
  "context_chunks",
  "context_chars",
] as const;

/** The keys that have a value. */
function pick(
  from: Record<string, unknown>,
  keys: readonly string[],
): Record<string, unknown> {
  return Object.fromEntries(
    keys.flatMap((key) => (from[key] == null ? [] : [[key, from[key]]])),
  );
}

/** The retriever a test starts from when none is picked: the first one that is wired. */
function presetRetriever({ nodes, edges }: TestGraph): TestNode | null {
  const retrievers = nodes.filter((n) => n.type === "retriever");
  const wired = retrievers.find((r) =>
    edges.some((e) => e.source === r.id || e.target === r.id),
  );
  return wired ?? retrievers[0] ?? null;
}

/**
 * The nodes of one retriever's path, followed along the edges. A canvas with one retriever
 * lends it its only embedder and generator, wired or not.
 */
function pathOf({ nodes, edges }: TestGraph, retriever: TestNode) {
  const of = (type: string) => nodes.filter((n) => n.type === type);
  const feeds = (from: TestNode, to: TestNode) =>
    edges.some((e) => e.source === from.id && e.target === to.id);
  const before = (node: TestNode, type: string) =>
    of(type).find((n) => feeds(n, node));
  const after = (node: TestNode, type: string) =>
    of(type).find((n) => feeds(node, n));
  const only = (type: string) =>
    of("retriever").length === 1 && of(type).length === 1
      ? of(type)[0]
      : undefined;

  const store = before(retriever, "vector_store");
  const embedder =
    before(store ?? retriever, "embedder") ?? only("embedder") ?? null;
  const rerankers = of("reranker").filter((n) => feeds(retriever, n));
  const answered = rerankers.find((n) => after(n, "generator"));
  const direct = after(retriever, "generator");
  const reranker = answered ?? (direct ? null : (rerankers[0] ?? null));
  const generator =
    (answered ? after(answered, "generator") : direct) ??
    only("generator") ??
    null;
  return { embedder, rerankers, reranker, generator };
}

/**
 * `notes` say where the test differs from a run; `blocked` says why it cannot be sent. null:
 * there is no retriever to test.
 */
export function testConfigFrom(
  graph: TestGraph,
  {
    embeddingModel,
    retriever: picked,
  }: { embeddingModel?: string; retriever?: string | null },
): {
  config: TestConfig;
  notes: string[];
  blocked: string | null;
  path: { retriever: string; reranker: string | null; generator: string | null };
} | null {
  const retriever =
    graph.nodes.find((n) => n.id === picked && n.type === "retriever") ??
    presetRetriever(graph);
  if (!retriever) return null;
  const { embedder, rerankers, reranker, generator } = pathOf(graph, retriever);
  const source = graph.nodes.find((n) => n.type === "source")?.config ?? {};
  const notes: string[] = [];

  const candidatesOf = (node: TestNode) =>
    (node.config.top_n as number | null | undefined) ?? RERANK_CANDIDATES;
  // As a run: a retriever with no top_k retrieves what its rerankers read.
  const depth =
    (retriever.config.top_k as number | null | undefined) ??
    (rerankers.length > 0
      ? Math.max(...rerankers.map(candidatesOf))
      : RETRIEVED);
  const filters = pick(
    (retriever.config.filters as Record<string, unknown> | null) ?? {},
    ["file_type", "metadata", "date_after", "date_before", "min_chunk_size"],
  );
  const chosen =
    source.mode === "documents"
      ? ((source.document_ids as string[] | null | undefined) ?? [])
      : null;
  if (chosen) filters.document_ids = chosen;
  const model =
    (embedder?.config.model as string | null | undefined) ?? embeddingModel;

  const retrieval = {
    method: (retriever.config.primary as string | undefined) ?? "hybrid",
    top_k: depth,
    ...pick(retriever.config, RETRIEVAL),
    ...(model && { embedding_model: model }),
    ...(Object.keys(filters).length > 0 && { filters }),
  };
  const rerank = reranker
    ? {
        method: (reranker.config.primary as string | undefined) ?? "bm25",
        ...pick(reranker.config, ["model", "parameters"]),
        top_k: (reranker.config.top_k as number | undefined) ?? RERANK_KEPT,
        // A reranker reads only its first `top_n` of what the retriever returns.
        candidates: candidatesOf(reranker),
      }
    : {};

  if (!generator) {
    notes.push(
      "There is no Generator node: the answer uses the server's default settings.",
    );
  } else if (generator.config.system_prompt) {
    notes.push(
      "The Generator's system prompt is left out: a test cannot send it. A run uses it.",
    );
  }
  return {
    config: {
      retrieval,
      rerank,
      generation: pick(generator?.config ?? {}, GENERATION),
      judge: true,
    } as unknown as TestConfig,
    notes,
    blocked:
      chosen && chosen.length === 0
        ? "Choose documents on the Source node."
        : null,
    path: {
      retriever: retriever.id,
      reranker: reranker?.id ?? null,
      generator: generator?.id ?? null,
    },
  };
}

/** Similarity scores of `semantic` only: other methods score on scales of their own. */
export function scoreInsight(
  scores: readonly number[],
  method: string,
  reranked: boolean,
): string | null {
  if (method !== "semantic" || reranked || scores.length === 0) return null;
  const [first, second] = [...scores].sort((a, b) => b - a);
  // Rounded: 0.5 - 0.35 is a little over 0.15 in floating point.
  const below = (other: number) => Number((first - other).toFixed(6));
  if (first < 0.5) {
    return "Low similarity: even the best passage may not be about the question.";
  }
  if (second !== undefined && below(second) > 0.15) {
    return "Clear separation: the best passage stands out from the rest.";
  }
  if (scores.length > 1 && below(Math.min(...scores)) < 0.05) {
    return "Scores are clustered: the passages may repeat each other. MMR could widen them.";
  }
  return null;
}
