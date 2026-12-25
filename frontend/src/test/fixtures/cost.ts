/** The cost estimate of a validation. */
import type { EstimatedCost } from "@/lib/cost-view";

export function estimate(over: Partial<EstimatedCost> = {}): EstimatedCost {
  return {
    status: "ok",
    currency: "USD",
    ingestion: 0.5,
    per_query: 0.002,
    monthly_queries: 2,
    total: 2.5,
    queries_per_month: 1000,
    doc_char_count: 1000,
    prices_as_of: "2026-12-01",
    prices_verified: false,
    notes: [],
    per_query_breakdown: { generation: 0.002 },
    ingestion_breakdown: { embedding: 0.5, contextual_chunking: 0 },
    ...over,
  };
}
