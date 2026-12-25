/**
 * The canvas as the body of `POST /projects/{id}/pipeline-test`, and a plain reading of the
 * scores that come back. Pure.
 *
 * The test searches the project's stored chunks: chunking is not part of it. Only each node's
 * primary technique is sent.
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

/** `notes` say where the test differs from a run. null: there is no retriever to test. */
export function testConfigFrom(
  { nodes, edges }: TestGraph,
  { embeddingModel }: { embeddingModel?: string },
): { config: TestConfig; notes: string[] } | null {
  const retriever = nodes.find((n) => n.type === "retriever");
  if (!retriever) return null;
  const reranker = nodes.find(
    (n) =>
      n.type === "reranker" &&
      edges.some((e) => e.source === retriever.id && e.target === n.id),
  );
  const find = (type: string) => nodes.find((n) => n.type === type)?.config;
  const source = find("source") ?? {};
  const generator = find("generator");
  const notes: string[] = [];

  const depth = retriever.config.top_k as number | null | undefined;
  const candidates =
    (reranker?.config.top_n as number | undefined) ?? RERANK_CANDIDATES;
  const filters = pick(
    (retriever.config.filters as Record<string, unknown> | null) ?? {},
    ["file_type", "metadata", "date_after", "date_before", "min_chunk_size"],
  );
  if (source.mode === "documents") filters.document_ids = source.document_ids;
  const model =
    (find("embedder")?.model as string | null | undefined) ?? embeddingModel;

  const retrieval = {
    method: (retriever.config.primary as string | undefined) ?? "hybrid",
    // A reranker reads only its first `top_n` of what the retriever returns.
    top_k: reranker
      ? Math.min(depth ?? candidates, candidates)
      : (depth ?? RETRIEVED),
    ...pick(retriever.config, RETRIEVAL),
    ...(model && { embedding_model: model }),
    ...(Object.keys(filters).length > 0 && { filters }),
  };
  const rerank = reranker
    ? {
        method: (reranker.config.primary as string | undefined) ?? "bm25",
        ...pick(reranker.config, ["model", "parameters"]),
        top_k: (reranker.config.top_k as number | undefined) ?? RERANK_KEPT,
      }
    : {};

  if (!generator) {
    notes.push(
      "There is no Generator node: the answer uses the server's default settings.",
    );
  } else if (generator.system_prompt) {
    notes.push(
      "The Generator's system prompt is left out: a test cannot send it. A run uses it.",
    );
  }
  return {
    config: {
      retrieval,
      rerank,
      generation: pick(generator ?? {}, GENERATION),
      judge: true,
    } as unknown as TestConfig,
    notes,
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
