import type { Strategy } from "@/lib/api/types";

export function strategy(
  category: Strategy["category"],
  id: string,
  change: Partial<Strategy> = {},
): Strategy {
  return {
    id,
    name: `${id} (${category})`,
    category,
    aliases: [],
    summary: `What ${id} does.`,
    guidance: `Guidance for ${id}.`,
    complexity: "simple",
    latency: "fast",
    cost: "free",
    accuracy_tier: "good",
    requires_llm: false,
    requires_gpu: false,
    use_when: [`use ${id}`],
    avoid_when: [`avoid ${id}`],
    best_for: [`best ${id}`],
    tradeoffs: `Tradeoffs of ${id}.`,
    pairs_with: [],
    pro_tip: `Tip for ${id}.`,
    example_config: { method: id },
    decision_factors: [`factor ${id}`],
    in_catalogue: true,
    available: true,
    unavailable_reason: null,
    ...change,
  };
}

export const RECURSIVE = strategy("chunking", "recursive", {
  name: "Recursive",
  summary: "Splits on paragraphs, then sentences.",
});
export const CONTEXTUAL_CHUNKING = strategy("chunking", "contextual", {
  name: "Contextual Chunking",
  summary: "Adds a note about the document to every chunk.",
  complexity: "advanced",
  cost: "moderate",
  requires_llm: true,
});
export const FIXED = strategy("chunking", "fixed", { name: "Fixed-Size" });
export const PARAGRAPH = strategy("chunking", "paragraph", {
  name: "Paragraph",
});
export const HYBRID = strategy("retrieval", "hybrid", { name: "Hybrid" });
export const CONTEXTUAL_RERANK = strategy("reranking", "contextual", {
  name: "Contextual Rerank",
  cost: "low",
});
export const COHERE = strategy("reranking", "cohere", {
  name: "Cohere Rerank",
  requires_gpu: true,
  available: false,
  unavailable_reason: "No Cohere API key is set.",
});

export const CATALOGUE = [
  RECURSIVE,
  CONTEXTUAL_CHUNKING,
  FIXED,
  PARAGRAPH,
  HYBRID,
  CONTEXTUAL_RERANK,
  COHERE,
];
