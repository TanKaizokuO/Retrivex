/** A stored analysis, an AI profile and selection, and an answer to a query. */
import type {
  AiSelection,
  ContentProfile,
  EnrichedQuery,
  ProjectAnalysis,
  QueryResult,
} from "@/lib/api/types";

const choice = (id: string, over: Record<string, unknown> = {}) => ({
  id,
  label: id.charAt(0).toUpperCase() + id.slice(1),
  strength: 0.8,
  confidence: 0.8,
  rule_id: "r",
  reasons: [`Reason for ${id}`],
  signals: {},
  params: {},
  executes_as: null,
  fallback_from: null,
  cost_note: null,
  ...over,
});

const stage = (name: string, id: string) => ({
  stage: name,
  primary: choice(id),
  augmentations: [],
  skipped: [],
});

export function analysis(over: Record<string, unknown> = {}): ProjectAnalysis {
  return {
    status: "ok",
    analyzed_at: "2026-01-02T03:04:05Z",
    analyzed_count: 1,
    failed_count: 0,
    corpus_size: "small",
    corpus_fingerprint: "f1",
    document_type: "txt",
    content_signals: {},
    profile_metrics: null,
    recommended_config: {},
    choices: {
      chunking: { method: "sentence", chunk_size: 800, overlap: 100 },
      retrieval: { strategy: "hybrid", augmentation: null },
      reranking: null,
      embedding_model: "retrivex-hash-384",
    },
    recommendation: {
      status: "ok",
      source: "rules",
      provider: "rule_based",
      mode: "profile",
      inputs: {},
      corpus_size: "small",
      priority: "speed",
      budget: "low",
      stages: {
        chunking: stage("chunking", "sentence"),
        embedding: stage("embedding", "retrivex-hash-384"),
        retrieval: stage("retrieval", "hybrid"),
        reranking: stage("reranking", "none"),
      },
      confidence: {
        overall: 0.7,
        per_stage: {
          chunking: 0.8,
          embedding: 0.5,
          retrieval: 0.8,
          reranking: 0.5,
        },
        scale: { points: [{ value: 0.5, meaning: "Default" }], formula: "" },
      },
      summary: "",
      warnings: [],
      why_not: [
        {
          stage: "retrieval",
          technique: "mmr",
          status: "available",
          available: true,
          reason: "Little repetition in the text",
          signals: {},
        },
      ],
      alternatives: [],
      estimates: {
        status: "ok",
        latency_ms: 40,
        latency_text: "~40ms",
        basis: "A table of typical latencies",
        prices_verified: false,
        cost_per_query_usd: null,
      },
      measured: {
        rank: 3,
        regret: 0.042,
        cells: 24,
        tied_cells: 2,
        metric: "mrr@10",
        group: "docs",
        measured_config: "sentence/hybrid/none",
        note: "An in-sample measurement, not independent validation.",
      },
    },
    ai_selection: null,
    ...over,
  } as unknown as ProjectAnalysis;
}

export function profile(over: Partial<ContentProfile> = {}): ContentProfile {
  return {
    content_types: ["prose"],
    domain: "legal_contracts",
    structure_level: "high",
    entity_density: "low",
    relationship_type: "cross_document",
    expected_query_types: ["lookup"],
    language_complexity: "medium",
    has_formulas: false,
    has_code: false,
    has_tables: true,
    has_images_referenced: false,
    has_cross_references: false,
    key_observations: ["Numbered clauses"],
    reasoning: "Contracts with clauses.",
    sample_queries: [],
    source: "fallback",
    analysis_history: [],
    ...over,
  };
}

export function selection(over: Partial<AiSelection> = {}): AiSelection {
  return {
    source: "fallback",
    error: "reply was not JSON",
    provider: "fake",
    model: "fake-model",
    corpus_size: "small",
    priority: "accuracy",
    budget: "moderate",
    stages: {
      chunking: [
        {
          id: "sentence",
          label: "Sentence",
          is_primary: true,
          confidence: 0.6,
          reasoning: "Short sentences",
          config: {},
          executes_as: null,
          source: "rules",
        },
      ],
      embedding: [],
      retrieval: [],
      reranking: [],
    },
    overall_confidence: null,
    why_not: [],
    rejected: [],
    adjustments: [],
    corpus_fingerprint: "f0",
    ...over,
  } as AiSelection;
}

export function hit(over: Partial<QueryResult> = {}): QueryResult {
  return {
    chunk_id: "c1",
    document_id: "d1",
    filename: "a.txt",
    text: "<img src=x onerror=alert(1)> is only text",
    start_char: 0,
    end_char: 40,
    metadata: {},
    score: 0.016393,
    scores: {},
    rank: 1,
    stage: "retrieval",
    ...over,
  } as QueryResult;
}

export function queryAnswer(
  query: string,
  over: Partial<EnrichedQuery> = {},
): EnrichedQuery {
  return {
    project_id: "p1",
    query,
    method: "hybrid",
    status: "ok",
    notes: [],
    legs: [],
    embedding: {
      model: "retrivex-hash-384",
      provider: "retrivex",
      dim: 384,
    },
    results: [hit()],
    augmentation: null,
    rerank: null,
    trace: {
      total_ms: 12,
      tokens: 0,
      cost_usd: null,
      stages: [
        {
          name: "retrieve",
          started: 0,
          ms: 10,
          provider: null,
          model: null,
          tokens: 0,
          cost_usd: null,
          status: "ok",
          detail: {},
        },
      ],
    },
    metrics: {
      embedding_ms: 1,
      augmentation_ms: 0,
      retrieval_ms: 10,
      total_ms: 12,
      scores: {
        count: 1,
        max: 0.016,
        min: 0.016,
        mean: 0.016,
        spread: 0,
        top_gap: 0,
      },
      index: {
        total_chunks: 4,
        embedded_chunks: 4,
        coverage_pct: 100,
        avg_chunk_chars: 40,
      },
      comparison_hint: "Compare strategies on the same question.",
    },
    ...over,
  } as unknown as EnrichedQuery;
}
