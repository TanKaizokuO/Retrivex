/** `calibration_bge_v2` as `GET /bench/report` serves it, with two of its groups. */
import type { BenchCalibration, BenchCell } from "@/lib/api/types";

export const BGE_CALIBRATION: BenchCalibration = {
  source: "calibration_bge_v2",
  embedder: "BAAI/bge-small-en-v1.5",
  embedding_provider: "local",
  llm_provider: "fake",
  label_source: "agent-curated (not human labels)",
  generated_at: "2026-12-23T21:13:35+00:00",
  git_sha: "6edf82a",
  in_sample: true,
  golden_counts: {
    total: 80,
    answerable: 75,
    unanswerable: 5,
    curated: 80,
    synthetic: 0,
  },
  rules_revision: 2,
  excluded_rerankers: ["llm_pointwise"],
  cells: 48,
  choices: [
    {
      key: "recommended",
      groups: 4,
      top1: 0.0,
      top3: 0.0,
      mean_regret: 0.11458047027290444,
      max_regret: 0.14912280701754377,
    },
    {
      key: "nearest",
      groups: 4,
      top1: 0.0,
      top3: 0.0,
      mean_regret: 0.12750353313840151,
      max_regret: 0.1645833333333333,
    },
    {
      key: "random",
      groups: 4,
      top1: 0.125,
      top3: 0.3333333333333333,
      mean_regret: 0.10411776203384618,
      max_regret: null,
    },
    {
      key: "default",
      groups: 4,
      top1: 0.0,
      top3: 1.0,
      mean_regret: 0.043505987190197715,
      max_regret: 0.05899470899470893,
    },
  ],
  groups: [
    {
      group: "code",
      documents: 2,
      answerable: 15,
      recommended_label:
        "code_aware-400 \u00b7 BAAI/bge-small-en-v1.5 \u00b7 hybrid(a=0.7) \u00b7 flashrank",
      recommended: {
        mrr: 0.6633333333333333,
        best_mrr: 0.7407407407407407,
        regret: 0.07740740740740737,
        rank: 13,
        cells: 49,
        tied_with_recommended: 0,
      },
      nearest_label:
        "recursive-512/50 \u00b7 BAAI/bge-small-en-v1.5 \u00b7 hybrid(a=0.7) \u00b7 bm25",
      nearest_exact: false,
      nearest: {
        mrr: 0.638888888888889,
        best_mrr: 0.7407407407407407,
        regret: 0.10185185185185175,
        rank: 16,
        cells: 48,
        tied_with_recommended: 8,
      },
      default: {
        mrr: 0.6817460317460318,
        best_mrr: 0.7407407407407407,
        regret: 0.05899470899470893,
        rank: 10,
        cells: 48,
        tied_with_recommended: 0,
      },
    },
    {
      group: "policy",
      documents: 2,
      answerable: 19,
      recommended_label:
        "heading_based-512 \u00b7 BAAI/bge-small-en-v1.5 \u00b7 hybrid(a=0.7) \u00b7 flashrank",
      recommended: {
        mrr: 0.8508771929824562,
        best_mrr: 1.0,
        regret: 0.14912280701754377,
        rank: 42,
        cells: 49,
        tied_with_recommended: 0,
      },
      nearest_label:
        "heading_based-1024 \u00b7 BAAI/bge-small-en-v1.5 \u00b7 hybrid(a=0.7) \u00b7 bm25",
      nearest_exact: false,
      nearest: {
        mrr: 0.868421052631579,
        best_mrr: 1.0,
        regret: 0.13157894736842102,
        rank: 31,
        cells: 48,
        tied_with_recommended: 5,
      },
      default: {
        mrr: 0.9605263157894737,
        best_mrr: 1.0,
        regret: 0.03947368421052633,
        rank: 8,
        cells: 48,
        tied_with_recommended: 0,
      },
    },
  ],
};

export function cell(
  id: string,
  mrr: number | null,
  cost: number | null,
  extra: Partial<BenchCell> = {},
): BenchCell {
  return {
    id,
    label: `config-${id}`,
    status: "ok",
    metrics: mrr === null ? {} : { "mrr@10": mrr },
    latency_ms: {},
    cost: { per_query_usd: cost },
    stub_llm: false,
    ...extra,
  };
}
