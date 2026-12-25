/** A recommendation as `POST /recommend` answers it, and the vocabulary it is read against. */
import type { RecommendationAnswer, Vocabulary } from "@/lib/api/types";

const PICKS = {
  chunking: {
    id: "recursive",
    label: "Recursive",
    params: { method: "recursive", chunk_size: 512, overlap: 50 },
  },
  embedding: {
    id: "retrivex-hash-384",
    label: "Offline hash embedder",
    params: {},
  },
  retrieval: {
    id: "hybrid",
    label: "Hybrid",
    params: { strategy: "hybrid" },
  },
  reranking: {
    id: "flashrank",
    label: "FlashRank",
    params: { method: "flashrank" },
  },
};

type Stage = keyof typeof PICKS;

const choice = (over: object) => ({
  confidence: 0.8,
  strength: 0.8,
  rule_id: "r",
  reasons: [],
  signals: {},
  params: {},
  executes_as: null,
  fallback_from: null,
  cost_note: null,
  ...over,
});

export function rec(
  over: Partial<Record<Stage, object>> & {
    augmentations?: Partial<Record<Stage, object[]>>;
    skipped?: Partial<Record<Stage, { id: string; reason: string }[]>>;
  } = {},
): RecommendationAnswer {
  const stages = Object.fromEntries(
    (Object.keys(PICKS) as Stage[]).map((stage) => [
      stage,
      {
        stage,
        primary: choice({ ...PICKS[stage], ...over[stage] }),
        augmentations: (over.augmentations?.[stage] ?? []).map(choice),
        skipped: over.skipped?.[stage] ?? [],
      },
    ]),
  );
  // What the server derives from the stages above (`recommend/choices.py`).
  const picked = (stage: Stage) => ({ ...PICKS[stage], ...over[stage] });
  const params = (stage: Stage) =>
    picked(stage).params as Record<string, string | number>;
  const rewrite = (
    over.augmentations?.retrieval as { id: string }[] | undefined
  )?.find((a) => a.id === "hyde" || a.id === "multi_query");
  const method = params("reranking").method;
  const choices = {
    chunking: {
      method: params("chunking").method,
      chunk_size: params("chunking").chunk_size,
      overlap: params("chunking").overlap,
    },
    retrieval: {
      strategy: params("retrieval").strategy,
      augmentation: rewrite?.id ?? null,
    },
    reranking: method === "none" ? null : { method, parameters: {} },
    embedding_model: picked("embedding").id,
  };
  return {
    status: "ok",
    choices,
    inputs: { doc_type: "legal" },
    priority: "accuracy",
    summary: "",
    warnings: [],
    stages,
    estimates: {
      status: "ok",
      latency_text: "~40ms",
      prices_verified: false,
      cost_per_query_usd: null,
    },
    measured: null,
  } as unknown as RecommendationAnswer;
}

const technique = (
  id: string,
  label: string,
  aliases: string[] = [],
  over: object = {},
) => ({ id, label, aliases, available: true, reason: null, ...over });

export function recommendVocabulary(): Vocabulary {
  return {
    stages: {
      chunking: [
        technique("recursive", "Recursive"),
        technique("sentence", "Sentence"),
      ],
      embedding: [
        technique("retrivex-hash-384", "Offline hash embedder"),
      ],
      retrieval: [
        technique("hybrid", "Hybrid"),
        technique("semantic", "Semantic", ["dense"]),
        technique("hyde", "HyDE"),
        technique("multi_query", "Multi-query"),
        technique("sub_query", "Sub-query", [], {
          available: false,
          reason: "Needs an LLM",
        }),
      ],
      reranking: [technique("flashrank", "FlashRank")],
    },
    enums: {
      doc_types: ["general", "legal"],
      corpus_sizes: ["small", "medium", "large"],
      query_types: ["factoid", "multi-hop"],
      priorities: ["accuracy", "speed", "cost"],
      budgets: ["moderate"],
    },
    defaults: { embedding_model: "retrivex-hash-384" },
  } as unknown as Vocabulary;
}
