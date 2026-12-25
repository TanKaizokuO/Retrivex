// covers: F-UI-37, F-UI-38
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BuilderContext, type BuilderEnv } from "@/components/builder/context";
import { RecommendationLoader } from "@/components/builder/recommendation-loader";
import { createBuilderStore } from "@/components/builder/store";
import { Wizard } from "@/components/builder/wizard";
import { buildLinearGraph, type PipelineGraph } from "@/lib/pipeline-graph";
import { json } from "@/test/fixtures/auth";
import { detail } from "@/test/fixtures/project";
import { rec, recommendVocabulary } from "@/test/fixtures/recommendation";
import rules from "@/test/fixtures/pipeline-rules.json";
import { renderWithClient } from "@/test/render";

let answer = () => json(rec());
let stored = detail();
const sent: unknown[] = [];

beforeEach(() => {
  answer = () => json(rec());
  stored = detail();
  sent.length = 0;
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (pathname.endsWith("/recommend")) {
      sent.push(await request.json());
      return answer();
    }
    return json(stored);
  });
});
afterEach(() => vi.unstubAllGlobals());

function open(graph?: PipelineGraph) {
  const store = createBuilderStore({
    id: "p",
    name: "Mine",
    project_id: "p1",
    nodes: [],
    edges: [],
    ...graph,
  });
  const env: BuilderEnv = {
    store,
    rules,
    vocabulary: recommendVocabulary(),
    openGuide: () => {},
  };
  renderWithClient(
    <BuilderContext value={env}>
      <Wizard />
      <RecommendationLoader />
    </BuilderContext>,
  );
  return store;
}

const press = (name: string) =>
  fireEvent.click(screen.getByRole("button", { name }));
const pick = (name: string | RegExp) =>
  fireEvent.click(screen.getByRole("radio", { name }));

function answerAll() {
  press("Wizard");
  pick("Legal");
  press("Next");
  pick(/^Small/);
  press("Next");
  pick(/^Factoid/);
  press("Next");
  pick("Accuracy");
  press("See recommendation");
}

describe("the wizard", () => {
  it("waits for a choice and sends exactly what the server reads", async () => {
    const store = open();
    press("Wizard");
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    answerAll();

    fireEvent.click(await screen.findByRole("button", { name: "Apply" }));
    expect(sent).toEqual([
      {
        doc_type: "legal",
        corpus_size: "small",
        query_type: "factoid",
        priority: "accuracy",
        budget: "moderate",
        has_gpu: false,
        has_metadata: false,
      },
    ]);
    expect(store.getState().nodes).toHaveLength(7);
    expect(store.getState().name).toBe("Legal Pipeline - accuracy");

    store.getState().undo();
    expect(store.getState().nodes).toHaveLength(0);
    expect(store.getState().name).toBe("Mine");
    store.getState().redo();
    expect(store.getState().name).toBe("Legal Pipeline - accuracy");
  });

  it("makes six nodes without a reranker", async () => {
    answer = () => json(rec({ reranking: { params: { method: "none" } } }));
    const store = open();
    answerAll();
    fireEvent.click(await screen.findByRole("button", { name: "Apply" }));
    expect(store.getState().nodes).toHaveLength(6);
  });

  it("shows the server's message and no result", async () => {
    answer = () =>
      json({ error: { code: "INTERNAL_ERROR", message: "Rules broke" } }, 500);
    open();
    answerAll();
    expect(await screen.findByRole("alert")).toHaveTextContent("Rules broke");
    expect(screen.queryByRole("button", { name: "Apply" })).toBeNull();
  });
});

describe("loading the project's recommendation", () => {
  beforeEach(() => {
    stored = detail({
      analysis_result: {
        recommendation: rec(),
        choices: null,
      } as unknown as NonNullable<typeof stored.analysis_result>,
    });
  });

  it("is not offered without one", async () => {
    stored = detail();
    open();
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Load recommendation" }),
      ).toBeNull(),
    );
  });

  it("asks before touching a canvas with nodes, and one undo reverts", async () => {
    const store = open(buildLinearGraph({ reranker: null }));
    const before = store.getState().nodes;
    fireEvent.click(
      await screen.findByRole("button", { name: "Load recommendation" }),
    );
    const dialog = screen.getByRole("dialog");
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Cancel" }),
    );
    expect(store.getState().nodes).toBe(before);
    expect(store.getState().past).toHaveLength(0);

    press("Load recommendation");
    press("Replace");
    expect(store.getState().nodes).toHaveLength(7);
    expect(store.getState().name).toBe("Legal RAG Pipeline");
    store.getState().undo();
    expect(store.getState().nodes).toHaveLength(6);
    expect(store.getState().name).toBe("Mine");
  });

  it("merges onto the nodes there and puts a missing one in its place", async () => {
    const graph = buildLinearGraph({
      reranker: null,
      generator: { temperature: 0.9 },
    });
    const store = open(graph);
    fireEvent.click(
      await screen.findByRole("button", { name: "Load recommendation" }),
    );
    press("Merge");
    const state = store.getState();
    expect(state.name).toBe("Mine");
    expect(state.nodes.map((n) => n.type).sort()).toEqual([
      "chunker",
      "embedder",
      "generator",
      "reranker",
      "retriever",
      "source",
      "vector_store",
    ]);
    const config = (type: string) =>
      state.nodes.find((n) => n.type === type)!.data.config!;
    expect(config("generator").temperature).toBe(0.9);
    expect(config("chunker").primary).toBe("recursive");
    const wires = state.edges.map((e) => `${e.source}>${e.target}`);
    expect(wires).toContain("retriever-1>reranker-1");
    expect(wires).toContain("reranker-1>generator-1");
    expect(wires).not.toContain("retriever-1>generator-1");
    store.getState().undo();
    expect(store.getState().nodes).toHaveLength(6);
  });
});
