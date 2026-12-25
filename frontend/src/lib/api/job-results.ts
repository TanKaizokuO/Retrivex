/**
 * `JobOut.result` is untyped in the contract. These check the parts the UI reads, so a result of
 * another shape is told apart from a real one instead of breaking the page.
 */
import type { CorpusAnalysis, ProjectAnalysis } from "@/lib/api/types";

export type ChunkRunFileStatus =
  "done" | "skipped" | "extraction_failed" | "chunking_failed";

export interface ChunkRunFile {
  filename: string;
  chunks: number;
  status: ChunkRunFileStatus;
  error?: string;
  /** Chunks whose context the model failed to write (contextual chunking). */
  context_failures?: number;
}

/** The result of a completed `project.chunk` job. */
export interface ChunkRunResult {
  status: "completed" | "partial";
  total_chunks: number;
  embedded_chunks: number;
  embedding_model: string;
  provider: string;
  /** Chunks longer than the model reads; null when it could not be counted. */
  truncated_chunks: number | null;
  files: ChunkRunFile[];
  embedding: { failed: number; failures: { error: string }[] };
}

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

export function isChunkRunResult(value: unknown): value is ChunkRunResult {
  return (
    isObject(value) &&
    (value.status === "completed" || value.status === "partial") &&
    typeof value.total_chunks === "number" &&
    typeof value.embedded_chunks === "number" &&
    typeof value.provider === "string" &&
    Array.isArray(value.files) &&
    value.files.every(
      (file) => isObject(file) && typeof file.filename === "string",
    ) &&
    isObject(value.embedding) &&
    typeof value.embedding.failed === "number" &&
    Array.isArray(value.embedding.failures)
  );
}

/**
 * The result of a completed `project.analyze` job that analysed something: the answer of the
 * inline analysis, where the recommendation is `pipeline_recommendation`. The project's stored
 * analysis, which calls it `recommendation`, is accepted too.
 */
export function isAnalysisResult(
  value: unknown,
): value is CorpusAnalysis | ProjectAnalysis {
  if (
    !isObject(value) ||
    (value.status !== "ok" && value.status !== "partial") ||
    typeof value.analyzed_at !== "string"
  ) {
    return false;
  }
  return (
    (isObject(value.pipeline_recommendation) && Array.isArray(value.files)) ||
    (isObject(value.recommendation) && isObject(value.recommended_config))
  );
}
