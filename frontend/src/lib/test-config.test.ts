// covers: F-QRY-03, F-UI-55
import { describe, expect, it } from "vitest";

import { scoreInsight, testConfigFrom, type TestNode } from "@/lib/test-config";

const node = (type: string, config: object = {}): TestNode => ({
  id: `${type}-1`,
  type,
  config: config as Record<string, unknown>,
});

function graph(...nodes: TestNode[]) {
  return {
    nodes,
    edges: nodes.slice(1).map((n, at) => ({
      source: nodes[at].id,
      target: n.id,
    })),
  };
}
const of = (...nodes: TestNode[]) =>
  testConfigFrom(graph(...nodes), { embeddingModel: "default-model" })!;

describe("testConfigFrom", () => {
  it("is null without a retriever", () => {
    expect(testConfigFrom(graph(node("source")), {})).toBeNull();
  });

  it("sends only the primary technique, and no reranking without a reranker", () => {
    const { config, notes } = of(
      node("retriever", {
        primary: "hybrid",
        techniques: [{ id: "hybrid" }, { id: "mmr" }],
        alpha: 0.3,
        top_k: null,
        augmentation: null,
        filters: { file_type: "md", metadata: null },
      }),
      node("generator", { temperature: 0.2, model: null }),
    );
    expect(config).toEqual({
      retrieval: {
        method: "hybrid",
        top_k: 5,
        alpha: 0.3,
        embedding_model: "default-model",
        filters: { file_type: "md" },
      },
      rerank: {},
      generation: { temperature: 0.2 },
      judge: true,
    });
    expect(notes).toEqual([]);
  });

  it("never sends the system prompt, and says so", () => {
    const { config, notes } = of(
      node("retriever"),
      node("generator", { system_prompt: "Be brief" }),
    );
    expect(JSON.stringify(config)).not.toContain("Be brief");
    expect(notes[0]).toMatch("system prompt is left out");
  });

  it("takes the chosen documents, the embedder's model and the reranker's counts", () => {
    const { config, notes } = of(
      node("source", { mode: "documents", document_ids: ["d1"] }),
      node("embedder", { model: "m" }),
      node("retriever", { primary: "semantic", top_k: 50 }),
      node("reranker", { primary: "bm25", top_n: 30, top_k: 3, model: null }),
    );
    expect(config.retrieval).toEqual({
      method: "semantic",
      top_k: 50,
      embedding_model: "m",
      filters: { document_ids: ["d1"] },
    });
    // As deep as a run; the reranker reads its first 30.
    expect(config.rerank).toEqual({
      method: "bm25",
      top_k: 3,
      candidates: 30,
    });
    expect(notes[0]).toMatch("no Generator node");
  });
});

describe("scoreInsight", () => {
  it.each([
    [[0.49, 0.2], "Low similarity"],
    [[0.9, 0.7], "Clear separation"],
    [[0.8, 0.79, 0.76], "clustered"],
  ])("reads %o", (scores, words) => {
    expect(scoreInsight(scores, "semantic", false)).toMatch(words);
  });

  it("says nothing at the thresholds, or for scores that are not similarities", () => {
    expect(scoreInsight([0.5, 0.35], "semantic", false)).toBeNull();
    expect(scoreInsight([0.8, 0.75], "semantic", false)).toBeNull();
    expect(scoreInsight([0.1], "hybrid", false)).toBeNull();
    expect(scoreInsight([0.1], "semantic", true)).toBeNull();
    expect(scoreInsight([], "semantic", false)).toBeNull();
  });
});
