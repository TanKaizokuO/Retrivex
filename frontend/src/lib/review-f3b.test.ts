// covers: F-QRY-03, F-UI-55
/** Review F3b: the tester sends one connected path of the canvas, as a run would read it. */
import { describe, expect, it } from "vitest";

import { testConfigFrom, type TestGraph } from "@/lib/test-config";

function graph(
  nodes: [string, string, object?][],
  ...edges: string[]
): TestGraph {
  return {
    nodes: nodes.map(([id, type, config]) => ({
      id,
      type,
      config: (config ?? {}) as Record<string, unknown>,
    })),
    edges: edges.map((edge) => {
      const [source, target] = edge.split(">");
      return { source, target };
    }),
  };
}

describe("testConfigFrom", () => {
  const forked = graph(
    [
      ["e2", "embedder", { model: "other" }],
      ["e1", "embedder", { model: "mine" }],
      ["s", "vector_store"],
      ["r", "retriever", { top_k: null }],
      ["a", "reranker", { primary: "bm25", top_n: 8, top_k: 2 }],
      ["b", "reranker", { primary: "bm25", top_n: 30, top_k: 4 }],
      ["g2", "generator", { temperature: 0.9 }],
      ["g1", "generator", { temperature: 0.1 }],
    ],
    "e1>s",
    "s>r",
    "r>a",
    "r>b",
    "a>g1",
  );

  it("follows the edges back to the embedder and on to the generator", () => {
    const { config } = testConfigFrom(forked, {})!;
    expect(config.retrieval!.embedding_model).toBe("mine");
    expect(config.generation).toEqual({ temperature: 0.1 });
  });

  it("retrieves as deep as a run and reranks the reranker's candidates", () => {
    const { config } = testConfigFrom(forked, {})!;
    // The retriever serves both rerankers: a run retrieves the larger of their candidates.
    expect(config.retrieval!.top_k).toBe(30);
    expect(config.rerank).toMatchObject({ top_k: 2, candidates: 8 });
  });

  it("borrows nothing from another branch", () => {
    const unwired = graph(
      [
        ["r1", "retriever"],
        ["r2", "retriever", { primary: "keyword" }],
        ["a", "reranker"],
        ["g", "generator", { temperature: 0.9 }],
      ],
      "r2>a",
      "a>g",
    );
    const { config, notes } = testConfigFrom(unwired, { retriever: "r1" })!;
    expect(config.rerank).toEqual({});
    expect(config.generation).toEqual({});
    expect(notes[0]).toMatch("no Generator node");
  });
});
