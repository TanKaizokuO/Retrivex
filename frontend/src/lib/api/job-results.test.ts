import { expect, it } from "vitest";

import { isAnalysisResult, isChunkRunResult } from "@/lib/api/job-results";
import { chunkResult } from "@/test/fixtures/project";

it("knows a chunk result from another job's", () => {
  expect(isChunkRunResult(chunkResult())).toBe(true);
  expect(isChunkRunResult(null)).toBe(false);
  expect(isChunkRunResult({ status: "completed", output: {} })).toBe(false);
  expect(isChunkRunResult({ ...chunkResult(), files: [null] })).toBe(false);
});

it("knows an analysis result", () => {
  const analysis = {
    status: "ok",
    analyzed_at: "2026-01-01T00:00:00Z",
    recommendation: {},
    recommended_config: {},
  };
  expect(isAnalysisResult(analysis)).toBe(true);
  expect(isAnalysisResult(chunkResult())).toBe(false);
  expect(isAnalysisResult(undefined)).toBe(false);
});

it("knows the result of an analysis job", () => {
  const result = {
    status: "partial",
    analyzed_at: "2026-01-01T00:00:00Z",
    files: [],
    pipeline_recommendation: { status: "ok" },
  };
  expect(isAnalysisResult(result)).toBe(true);
  expect(isAnalysisResult({ ...result, status: "failed" })).toBe(false);
});
