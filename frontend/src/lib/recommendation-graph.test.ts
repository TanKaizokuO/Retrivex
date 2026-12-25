// covers: F-UI-35, F-UI-53
import { describe, expect, it } from "vitest";

import type { RecommendationAnswer, Vocabulary } from "@/lib/api/types";
import { connectionProblem } from "@/lib/connection-rules";
import cases from "@/lib/recommendation-graph.fixtures.json";
import {
  recommendationName,
  recommendationToGraph,
} from "@/lib/recommendation-graph";
import { rec, recommendVocabulary } from "@/test/fixtures/recommendation";
import rules from "@/test/fixtures/pipeline-rules.json";

const origin = { kind: "wizard" } as const;
const of = (r: RecommendationAnswer, vocabulary: Vocabulary = recommendVocabulary()) =>
  recommendationToGraph(r, vocabulary, { origin });
const config = (graph: ReturnType<typeof of>["graph"], type: string) =>
  graph.nodes.find((n) => n.type === type)!.config as Record<string, unknown>;

describe("the server's choices", () => {
  // `tests/unit/test_recommendation_graph_fixtures.py` holds the fixtures to the server's rule.
  it.each(Object.entries(cases))("are what the graph runs: %s", (_, c) => {
    const answered = { ...c.recommendation, choices: c.choices };
    const { graph } = of(answered as unknown as RecommendationAnswer);
    const retriever = config(graph, "retriever");
    // A technique this vocabulary does not list is left to the node's default.
    if (retriever.primary !== undefined) {
      expect(retriever.primary).toBe(c.choices.retrieval.strategy);
    }
    expect(graph.nodes.some((n) => n.type === "reranker")).toBe(
      c.choices.reranking !== null &&
        c.choices.reranking.method === "flashrank",
    );
  });

  it("are not derived again from the stages", () => {
    const answered = rec();
    answered.choices.retrieval.strategy = "semantic";
    expect(config(of(answered).graph, "retriever").primary).toBe("semantic");
  });
});

describe("recommendationToGraph", () => {
  it("makes seven nodes that the connection rules accept", () => {
    const { graph, notApplied } = of(rec());
    expect(graph.nodes).toHaveLength(7);
    expect(graph.settings.origin).toEqual({ kind: "wizard" });
    expect(config(graph, "chunker")).toEqual({
      primary: "recursive",
      chunk_size: 512,
      overlap: 50,
    });
    expect(config(graph, "embedder")).toEqual({
      model: "retrivex-hash-384",
    });
    expect(notApplied).toEqual([]);
    const nodes = graph.nodes.map(({ id, type }) => ({ id, type }));
    graph.edges.forEach((edge, at) => {
      expect(
        connectionProblem(rules, nodes, graph.edges.slice(0, at), edge),
      ).toBeNull();
    });
  });

  it("leaves the reranker node out when none was picked", () => {
    const { graph } = of(rec({ reranking: { params: { method: "none" } } }));
    expect(graph.nodes.map((n) => n.type)).not.toContain("reranker");
    expect(graph.nodes).toHaveLength(6);
  });

  it("uses what a choice runs as, and finds it under an alias", () => {
    const { graph, notApplied } = of(
      rec({
        retrieval: { id: "dense_search", params: { strategy: "dense" } },
      }),
    );
    expect(config(graph, "retriever").primary).toBe("dense");
    expect(notApplied).toEqual([]);
  });

  it("lists what cannot be used and leaves the node at its default", () => {
    const vocabulary = recommendVocabulary();
    const hybrid = vocabulary.stages.retrieval.find((t) => t.id === "hybrid")!;
    Object.assign(hybrid, { available: false, reason: "No index here" });
    const { graph, notApplied } = of(rec(), vocabulary);
    expect(config(graph, "retriever").primary).toBeUndefined();
    expect(notApplied).toEqual([{ name: "Hybrid", reason: "No index here" }]);
  });

  it("names every addition, replaced pick and skipped technique", () => {
    const { notApplied } = of(
      rec({
        retrieval: { fallback_from: "sub_query" },
        reranking: { params: { method: "none" } },
        augmentations: {
          retrieval: [
            { id: "hyde", label: "HyDE" },
            { id: "multi_query", label: "Multi-query" },
            {
              id: "contextual_retrieval",
              label: "Contextual retrieval",
              executes_as: "chunking:contextual",
            },
          ],
          reranking: [
            {
              id: "lost_in_middle",
              label: "Lost in the middle",
              executes_as: "reranking:lost_in_middle",
            },
          ],
        },
        skipped: {
          retrieval: [
            { id: "sub_query", reason: "Needs an LLM" },
            { id: "multi_scale_indexing", reason: "Not built" },
          ],
        },
      }),
    );
    expect(notApplied.map((n) => n.name)).toEqual([
      "Sub-query",
      "Multi-query",
      "Contextual retrieval",
      "multi scale indexing",
      "Lost in the middle",
    ]);
    expect(notApplied[0].reason).toBe("Needs an LLM; Hybrid is used instead");
    expect(notApplied[2].reason).toMatch("Chunker node");
    expect(notApplied[4].reason).toMatch("add a Reranker node");
  });

  it("is named from the document type, with the priority from the wizard", () => {
    expect(recommendationName(rec(), "wizard")).toBe(
      "Legal Pipeline - accuracy",
    );
    expect(recommendationName(rec(), "recommendation")).toBe(
      "Legal RAG Pipeline",
    );
    expect(
      recommendationName({ ...rec(), inputs: {} }, "recommendation"),
    ).toBe("AI RAG Pipeline");
  });
});
