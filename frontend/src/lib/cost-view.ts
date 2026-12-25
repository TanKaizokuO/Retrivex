/**
 * The validation's cost estimate as the builder shows it. Pure. An amount the server does not
 * have is said so, never shown as zero.
 */
import type { components } from "@/lib/api/schema";
import { formatUsd } from "@/lib/format";

export type EstimatedCost = components["schemas"]["EstimatedCostOut"];

export interface CostChip {
  label: string;
  /** Under $0.01 per query is ok, up to $0.05 a warning, above that danger. */
  tone: "ok" | "warn" | "danger" | "unknown";
}

export function costChip(
  cost: EstimatedCost,
  warnings: readonly { code: string }[],
): CostChip {
  const amount = cost.per_query;
  if (amount === null) {
    return {
      label: warnings.some((w) => w.code === "cost_unpriced")
        ? "No price for this model"
        : "No cost estimate",
      tone: "unknown",
    };
  }
  return {
    label: `${formatUsd(amount)} per query`,
    tone: amount < 0.01 ? "ok" : amount <= 0.05 ? "warn" : "danger",
  };
}

const PARTS: Record<string, string> = {
  query_embedding: "Embedding the question",
  augmentation_llm: "Rewriting the question",
  augmentation_embedding: "Embedding the rewrites",
  generation: "Writing the answer",
  rerank: "Reranking",
  embedding: "Embedding the documents",
  contextual_chunking: "Writing context for the chunks",
};

export type Row = [name: string, amount: string];

/** One row per part of the server's breakdown. */
export function partRows(parts: Record<string, number> | null): Row[] {
  return Object.entries(parts ?? {}).map(([key, amount]) => [
    PARTS[key] ?? key.replaceAll("_", " "),
    formatUsd(amount),
  ]);
}

/** Once, per month and both. Without documents, what depends on their size is not an amount. */
export function totalRows(cost: EstimatedCost): Row[] {
  const sized = cost.doc_char_count > 0;
  const needs = "Attach documents to estimate";
  return [
    ["Once, to index the documents", sized ? formatUsd(cost.ingestion) : needs],
    ["Queries, per month", formatUsd(cost.monthly_queries)],
    ["Indexing and one month", sized ? formatUsd(cost.total) : needs],
  ];
}
