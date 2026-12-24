/**
 * The strategy guide's types, labels and client-side rules. An id is unique only inside its
 * category (`sentence_window` and `contextual` exist twice), so a strategy is always named by both.
 */
import type { Strategy } from "@/lib/api/types";

export type StrategyCategory = Strategy["category"];
export type StrategyRef = { category: StrategyCategory; id: string };

export const CATEGORIES: readonly StrategyCategory[] = [
  "chunking",
  "retrieval",
  "reranking",
];

export const CATEGORY_LABELS: Record<StrategyCategory, string> = {
  chunking: "Chunking",
  retrieval: "Retrieval",
  reranking: "Reranking",
};

/** What a pipeline node with no method chosen opens. */
export const DEFAULT_STRATEGY: Record<StrategyCategory, StrategyRef> = {
  chunking: { category: "chunking", id: "recursive" },
  retrieval: { category: "retrieval", id: "semantic" },
  reranking: { category: "reranking", id: "cross_encoder" },
};

export const COMPLEXITY_LABELS: Record<Strategy["complexity"], string> = {
  simple: "Low",
  moderate: "Medium",
  advanced: "High",
};
export const LATENCY_LABELS: Record<Strategy["latency"], string> = {
  fast: "Fast",
  moderate: "Moderate",
  slow: "Slow",
};
export const COST_LABELS: Record<Strategy["cost"], string> = {
  free: "Free",
  low: "Low",
  moderate: "Moderate",
  high: "High",
};
export const ACCURACY_LABELS: Record<Strategy["accuracy_tier"], string> = {
  baseline: "Baseline",
  good: "Good",
  excellent: "Excellent",
  "state-of-art": "State of the art",
};

export function parseCategory(value: string | null): StrategyCategory | null {
  return CATEGORIES.find((category) => category === value) ?? null;
}

/**
 * Whether the text can be an id or an alias at all. Anything else is not asked for: in a path, a
 * `.` or `..` would reach another route.
 */
export function isStrategyId(id: string): boolean {
  return /^[A-Za-z0-9_-]{1,100}$/.test(id);
}

export function sameStrategy(a: StrategyRef, b: StrategyRef): boolean {
  return a.category === b.category && a.id === b.id;
}

export interface Filters {
  text: string;
  complexity: "any" | Strategy["complexity"];
  freeOnly: boolean;
  noGpu: boolean;
  llm: "any" | "yes" | "no";
}

export const NO_FILTERS: Filters = {
  text: "",
  complexity: "any",
  freeOnly: false,
  noGpu: false,
  llm: "any",
};

export function filterStrategies<S extends Strategy>(
  list: readonly S[],
  filters: Filters,
): S[] {
  const needle = filters.text.trim().toLowerCase();
  return list.filter(
    (s) =>
      (s.name.toLowerCase().includes(needle) ||
        s.summary.toLowerCase().includes(needle)) &&
      (filters.complexity === "any" || s.complexity === filters.complexity) &&
      (!filters.freeOnly || s.cost === "free") &&
      (!filters.noGpu || !s.requires_gpu) &&
      (filters.llm === "any" || s.requires_llm === (filters.llm === "yes")),
  );
}

export const MAX_COMPARE = 3;

/** Adds or removes `ref`. A fourth is refused and the list stays as it was. */
export function toggleCompare(
  refs: readonly StrategyRef[],
  ref: StrategyRef,
): { refs: StrategyRef[]; refused: boolean } {
  const rest = refs.filter((other) => !sameStrategy(other, ref));
  if (rest.length < refs.length) return { refs: rest, refused: false };
  if (refs.length >= MAX_COMPARE) return { refs: [...refs], refused: true };
  return {
    refs: [...refs, { category: ref.category, id: ref.id }],
    refused: false,
  };
}
