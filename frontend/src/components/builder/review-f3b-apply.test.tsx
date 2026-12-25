// covers: F-UI-35, F-UI-53
/** Review F3b, applying a recommendation: findings 4, 6 and 9. */
import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BuilderContext, type BuilderEnv } from "@/components/builder/context";
import { RecommendationLoader } from "@/components/builder/recommendation-loader";
import { createBuilderStore } from "@/components/builder/store";
import {
  buildLinearGraph,
  graphFromChoices,
  type PipelineGraph,
} from "@/lib/pipeline-graph";
import { json } from "@/test/fixtures/auth";
import { detail } from "@/test/fixtures/project";
import { rec, recommendVocabulary } from "@/test/fixtures/recommendation";
import rules from "@/test/fixtures/pipeline-rules.json";
import { renderWithClient } from "@/test/render";

let recommendation = rec();

beforeEach(() => {
  recommendation = rec();
  vi.stubGlobal("fetch", async () =>
    json(
      detail({
        analysis_result: {
          recommendation,
          choices: recommendation.choices,
        } as never,
      }),
    ),
  );
});
afterEach(() => vi.unstubAllGlobals());

const storeOf = (graph: PipelineGraph) =>
  createBuilderStore({ id: "p", name: "Mine", project_id: "p1", ...graph });

async function open(graph: PipelineGraph) {
  const store = storeOf(graph);
  const env: BuilderEnv = {
    store,
    rules,
    vocabulary: recommendVocabulary(),
    openGuide: () => {},
  };
  renderWithClient(
    <BuilderContext value={env}>
      <RecommendationLoader />
    </BuilderContext>,
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Load recommendation" }),
  );
  return store;
}

function graph(
  nodes: [string, string, object?][],
  ...edges: string[]
): PipelineGraph {
  return {
    nodes: nodes.map(([id, type, config], at) => ({
      id,
      type,
      position: { x: at * 100, y: 0 },
      config: (config ?? {}) as Record<string, unknown>,
    })),
    edges: edges.map((edge) => {
      const [source, target] = edge.split(">");
      return { source, target };
    }),
    settings: {},
  } as unknown as PipelineGraph;
}

/** Two retrievers whose generators are listed crosswise. */
const crossed = () =>
  graph(
    [
      ["s", "source"],
      ["c", "chunker"],
      ["e", "embedder"],
      ["v", "vector_store"],
      ["r1", "retriever", { primary: "semantic" }],
      ["r2", "retriever", { primary: "keyword" }],
      ["g2", "generator"],
      ["g1", "generator"],
    ],
    "s>c",
    "c>e",
    "e>v",
    "v>r1",
    "v>r2",
    "r1>g1",
    "r2>g2",
  );

const recommended = () =>
  graphFromChoices(rec().choices, { kind: "recommendation" });
const wires = (store: ReturnType<typeof storeOf>) =>
  store.getState().edges.map((e) => `${e.source}>${e.target}`);
const configOf = (store: ReturnType<typeof storeOf>, id: string) =>
  store.getState().nodes.find((n) => n.id === id)!.data.config!;

describe("merging", () => {
  it("puts a new reranker on the edge that leaves its retriever", () => {
    const store = storeOf(crossed());
    store.getState().mergeGraph(recommended(), rules);
    const found = wires(store);
    expect(found).toContain("r1>reranker-1");
    expect(found).toContain("reranker-1>g1");
    expect(found).not.toContain("r1>g1");
    expect(found).toContain("r2>g2");
  });

  it("puts a new generator behind the reranker that is there", () => {
    const store = storeOf(
      graph(
        [
          ["r", "retriever"],
          ["k", "reranker"],
        ],
        "r>k",
      ),
    );
    store
      .getState()
      .mergeGraph(buildLinearGraph({ reranker: null }), rules);
    expect(wires(store)).toContain("k>generator-1");
    expect(wires(store)).not.toContain("r>generator-1");
  });

  it.each([
    [{ primary: "hyde" }, { augmentation: "multi_query" }],
    [{ primary: "hybrid", augmentation: "multi_query" }, { primary: "hyde" }],
  ])("leaves no rewrite beside a strategy that excludes it: %o", (own, over) => {
    const store = storeOf(graph([["r", "retriever", own]]));
    store
      .getState()
      .mergeGraph(graph([["x", "retriever", over]]), rules);
    expect(configOf(store, "r").primary).toBe("hyde");
    expect(configOf(store, "r").augmentation).toBeNull();
  });
});

describe("the dialog", () => {
  const merged = () => screen.getByRole("region", { name: "If you merge" });

  it("says that a reranker the recommendation lacks stays", async () => {
    recommendation = rec({ reranking: { params: { method: "none" } } });
    await open(buildLinearGraph({ reranker: { primary: "flashrank" } }));
    expect(merged()).toHaveTextContent("Your reranker stays: FlashRank.");
    expect(within(merged()).getByText("Reranking").nextSibling).toHaveTextContent(
      "FlashRank",
    );
  });

  it("shows what a merge keeps where the recommendation has a default", async () => {
    recommendation = rec({
      embedding: { id: "not-listed", label: "Elsewhere" },
    });
    await open(
      buildLinearGraph({
        reranker: null,
        embedder: { model: "retrivex-hash-384" },
      }),
    );
    expect(within(merged()).getByText("Embedding").nextSibling).toHaveTextContent(
      "Offline hash embedder",
    );
  });

  it("says that only the first node of a type is changed", async () => {
    await open(crossed());
    expect(merged()).toHaveTextContent(
      "Only the first Retriever is changed: the canvas has 2.",
    );
    expect(merged()).toHaveTextContent(
      "Only the first Generator is changed: the canvas has 2.",
    );
  });

  it("keeps the canvas's documents when it replaces", async () => {
    const source = { mode: "documents" as const, document_ids: ["d1"] };
    const store = await open(buildLinearGraph({ source, reranker: null }));
    expect(screen.getByRole("dialog")).toHaveTextContent(
      "Documents1 chosen document",
    );
    fireEvent.click(screen.getByRole("button", { name: "Replace" }));
    expect(configOf(store, "source-1")).toEqual(source);
  });
});
