/**
 * What a node field is worth when it was never set, and the words that go with it. Both read
 * the vocabulary's `defaults` and schemas, so a form and its badge cannot disagree. Pure.
 */
import type { NodeType } from "@/components/builder/types";
import type { Vocabulary } from "@/lib/api/types";
import type { Config } from "@/lib/technique-ops";

export interface Badge {
  label: "Recommended" | "Auto";
  reason: string;
}

/** Fields whose unset value means "the server chooses". */
const AUTO: Readonly<Record<string, string>> = {
  top_k: "The server chooses: 5, or the reranker's candidates when one follows.",
  embedding_model: "The server's embedding model.",
  model: "The server's embedding model.",
};

const REASONS: Readonly<Record<string, string>> = {
  chunk_size: "The server's default chunk size, in characters.",
  overlap: "The server's default: a little text repeats across a boundary.",
  top_k: "The server's default number of results.",
  alpha: "The server's default: meaning counts for more than exact words.",
  mmr_lambda: "The server's default: relevance and variety weigh equally.",
  fetch_k: "The server's default number of candidates.",
  rrf_k: "The server's default for merging ranked lists.",
};

/**
 * The server's defaults for one node type: the schema's own, with `defaults` over them for the
 * keys the node has. `top_k` of a retriever and the embedder's `model` stay null: the server
 * chooses.
 */
export function defaultConfigFor(
  type: NodeType,
  vocabulary: Vocabulary,
): Config {
  const schema = vocabulary.node_types.find((t) => t.type === type)
    ?.config_schema as
    | { properties?: Record<string, { default?: unknown }> }
    | null
    | undefined;
  const config: Config = {};
  for (const [key, property] of Object.entries(schema?.properties ?? {})) {
    if (property.default === undefined) continue;
    const server =
      property.default === null ? undefined : vocabulary.defaults?.[key];
    config[key] = server ?? property.default;
  }
  return config;
}

/**
 * The badge of a field while it holds the server's default; null once it was changed. `value`
 * null or undefined is a field left to the server.
 */
export function badgeFor(
  key: string,
  value: unknown,
  vocabulary: Vocabulary,
): Badge | null {
  if (value === null || value === undefined) {
    return Object.hasOwn(AUTO, key)
      ? { label: "Auto", reason: AUTO[key] }
      : null;
  }
  const defaults = vocabulary.defaults ?? {};
  if (!Object.hasOwn(defaults, key) || defaults[key] !== value) return null;
  // The embedder's model: naming the default is not the same as leaving it to the server.
  if (key === "embedding_model") {
    return { label: "Auto", reason: AUTO.embedding_model };
  }
  return {
    label: "Recommended",
    reason: REASONS[key] ?? "The server's default.",
  };
}
