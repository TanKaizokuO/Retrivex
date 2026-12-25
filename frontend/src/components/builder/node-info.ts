/** What the canvas says about a node: icon, words, summary and server defaults. Pure. */
import {
  ArrowDownNarrowWide,
  Binary,
  Database,
  FileText,
  Scissors,
  Search,
  Sparkles,
  type LucideIcon,
} from "lucide-react";

import type { NodeRunState, NodeType } from "@/components/builder/types";
import type { PipelineRules, Vocabulary } from "@/lib/api/types";
import { typeLabel } from "@/lib/connection-rules";
import { DEFAULT_STRATEGY, type StrategyRef } from "@/lib/guide";
import {
  techniqueList,
  type Config,
  type TechniqueContext,
} from "@/lib/technique-ops";

interface NodeInfo {
  icon: LucideIcon;
  description: string;
  /** For the types with a technique list: its stage in the vocabulary and in the guide. */
  stage?: StrategyRef["category"];
}

export const NODE_INFO: Record<NodeType, NodeInfo> = {
  source: { icon: FileText, description: "The documents to search." },
  chunker: {
    icon: Scissors,
    description: "Splits documents into passages.",
    stage: "chunking",
  },
  embedder: { icon: Binary, description: "Turns passages into vectors." },
  vector_store: { icon: Database, description: "Keeps the vectors." },
  retriever: {
    icon: Search,
    description: "Finds passages for a question.",
    stage: "retrieval",
  },
  reranker: {
    icon: ArrowDownNarrowWide,
    description: "Orders the found passages again.",
    stage: "reranking",
  },
  generator: { icon: Sparkles, description: "Writes the answer." },
};

/** The builder's name for what writes answers when no language model is configured. */
export const STUB_MODEL = "Offline stub model";

export const GROUPS = ["Source", "Processing", "Retrieval", "Output"] as const;

export const GROUP_COLORS: Record<string, string> = {
  Source: "var(--chart-1)",
  Processing: "var(--chart-3)",
  Retrieval: "var(--chart-4)",
  Output: "var(--chart-5)",
};

export function groupColor(rules: PipelineRules, type: string): string {
  const group = rules.node_types.find((t) => t.type === type)?.group ?? "";
  return GROUP_COLORS[group] ?? "var(--border-strong)";
}

export function schemaDefault(
  vocabulary: Vocabulary,
  type: NodeType,
  key: string,
): unknown {
  const schema = vocabulary.node_types.find((t) => t.type === type)
    ?.config_schema as
    | { properties?: Record<string, { default?: unknown }> }
    | null
    | undefined;
  return schema?.properties?.[key]?.default;
}

export function techniqueContext(
  vocabulary: Vocabulary,
  type: NodeType,
): TechniqueContext {
  const stage = NODE_INFO[type].stage;
  const fallback = schemaDefault(vocabulary, type, "primary");
  return {
    defaultPrimary:
      typeof fallback === "string"
        ? fallback
        : stage
          ? DEFAULT_STRATEGY[stage].id
          : "",
    reranker: type === "reranker",
  };
}

/** The technique that runs. */
export function primaryOf(
  vocabulary: Vocabulary,
  type: NodeType,
  config: Config,
): string {
  return techniqueList(config, techniqueContext(vocabulary, type)).primary;
}

/**
 * One line about a node's settings; what is not set is what the server would take. `documents` is
 * what a source node names: null while the names are not known.
 */
export function nodeSummary(
  vocabulary: Vocabulary,
  type: NodeType,
  config: Config,
  source: { hasProject: boolean; documents: string[] | null },
): string {
  const value = (key: string, fallback?: unknown) =>
    String(config[key] ?? fallback ?? schemaDefault(vocabulary, type, key));
  switch (type) {
    case "source": {
      if (config.mode === "documents") {
        const ids = (config.document_ids as string[] | undefined) ?? [];
        if (ids.length === 0) return "No document";
        return source.documents?.join(", ") ?? `${ids.length} selected`;
      }
      return source.hasProject ? "All project documents" : "No document";
    }
    case "chunker":
      return `${value("chunk_size")} chars, ${value("overlap")} overlap`;
    case "embedder":
      return value("model", vocabulary.defaults.embedding_model);
    case "vector_store":
      return value("provider", "pgvector");
    case "retriever":
      return `top_k=${value("top_k", "auto")}`;
    case "reranker":
      return `top_n=${value("top_n")}, keep ${value("top_k")}`;
    case "generator": {
      // Without a language model none that is named would answer.
      const model =
        vocabulary.llm.configured === false
          ? STUB_MODEL
          : value(
              "model",
              vocabulary.llm.default_model ?? "server default model",
            );
      return `${model}, temp=${value("temperature")}`;
    }
  }
}

/** Each node's name. Nodes without a label of their own that share a type are numbered. */
export function nodeTitles(
  nodes: readonly {
    id: string;
    type?: string;
    data: { label?: string | null };
  }[],
  rules: PipelineRules,
): Map<string, string> {
  const count = new Map<string, number>();
  for (const { type = "" } of nodes) {
    count.set(type, (count.get(type) ?? 0) + 1);
  }
  const seen = new Map<string, number>();
  return new Map(
    nodes.map(({ id, type = "", data }) => {
      const at = (seen.get(type) ?? 0) + 1;
      seen.set(type, at);
      const name = typeLabel(rules, type);
      return [
        id,
        data.label || ((count.get(type) ?? 0) > 1 ? `${name} ${at}` : name),
      ];
    }),
  );
}

/** Splits `id\ntext`, the form in which a store selector hands out pairs that compare as strings. */
export function pair(line: string): [string, string] {
  const at = line.indexOf("\n");
  return [line.slice(0, at), line.slice(at + 1)];
}

export function runStatusText(run: NodeRunState | undefined): string {
  switch (run?.status) {
    case "pending":
      return "Waiting";
    case "running":
      return "Running";
    case "completed":
      return run.ms == null ? "Completed" : `Completed in ${run.ms} ms`;
    case "error":
      return run.message ? `Failed: ${run.message}` : "Failed";
    default:
      return run?.message ? `Not run: ${run.message}` : "Not run";
  }
}
