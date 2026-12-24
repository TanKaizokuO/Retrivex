// covers: F-UI-16
import { describe, expect, it } from "vitest";

import {
  augmentationOptions,
  buildQuery,
  queryErrors,
  strategyOptions,
  toNumber,
  type QueryForm,
} from "@/lib/query-options";
import { vocabulary } from "@/test/fixtures/project";

const form = (over: Partial<QueryForm> = {}): QueryForm => ({
  query: "notice period",
  method: "hybrid",
  augmentation: null,
  topK: 5,
  alpha: 0.7,
  mmrLambda: 0.5,
  rerank: null,
  documentIds: [],
  ...over,
});

describe("the strategies", () => {
  it("are the registry's, with the reason an unavailable one has", () => {
    const options = strategyOptions(vocabulary);
    expect(options.map((option) => option.value)).not.toContain("graph_rag");
    expect(options.map((option) => option.value)).toContain("self_query");
    expect(options.find((o) => o.value === "self_query")).toMatchObject({
      available: false,
      reason: "Not built yet",
    });
  });

  it("offers a rewrite for each augmented one", () => {
    expect(augmentationOptions(vocabulary).map((o) => o.value)).toEqual([
      "hyde",
      "multi_query",
      "expansion",
    ]);
  });
});

describe("the request", () => {
  it("is not built for a blank query", () => {
    expect(buildQuery(form({ query: "  \n " }))).toBeNull();
  });

  it("sends only what applies", () => {
    expect(buildQuery(form({ query: " a " }))).toEqual({
      query: "a",
      method: "hybrid",
      top_k: 5,
      alpha: 0.7,
    });
    expect(buildQuery(form({ method: "mmr" }))).toEqual({
      query: "notice period",
      method: "mmr",
      top_k: 5,
      mmr_lambda: 0.5,
    });
    expect(buildQuery(form({ documentIds: ["d1"] }))?.filters).toEqual({
      document_ids: ["d1"],
    });
  });

  it.each(["hyde", "multi_query", "query_expansion"])(
    "never adds a rewrite to %s",
    (method) => {
      const body = buildQuery(form({ method, augmentation: "hyde" }));
      expect(body).not.toHaveProperty("augmentation");
      expect(body).not.toHaveProperty("alpha");
    },
  );

  it("gives a reranker more chunks than are kept, unless it only reorders", () => {
    expect(
      buildQuery(form({ rerank: { method: "bm25", reorders: false } })),
    ).toMatchObject({ top_k: 20, rerank: { method: "bm25", top_k: 5 } });
    expect(
      buildQuery(
        form({ rerank: { method: "lost_in_middle", reorders: true } }),
      ),
    ).toMatchObject({ top_k: 5, rerank: { top_k: 5 } });
  });

  it("refuses values out of range", () => {
    expect(queryErrors(form({ query: "😀".repeat(2000) }))).toEqual({});
    expect(queryErrors(form({ query: "a".repeat(2001) })).query).toBe(
      "Use at most 2000 characters (now 2001)",
    );
    for (const topK of [null, 0, 1.5, 21]) {
      expect(buildQuery(form({ topK }))).toBeNull();
    }
    expect(buildQuery(form({ alpha: 1.1 }))).toBeNull();
    expect(
      buildQuery(form({ method: "semantic", alpha: null })),
    ).not.toBeNull();
    expect(toNumber("")).toBeNull();
    expect(toNumber("0.5")).toBe(0.5);
  });
});
