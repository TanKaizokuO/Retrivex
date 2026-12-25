// covers: F-UI-37, F-UI-38, F-UI-39
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BuilderContext, type BuilderEnv } from "@/components/builder/context";
import { RecommendationLoader } from "@/components/builder/recommendation-loader";
import { createBuilderStore } from "@/components/builder/store";
import { TesterPanel } from "@/components/builder/tester-panel";
import { Wizard } from "@/components/builder/wizard";
import { buildLinearGraph, type PipelineGraph } from "@/lib/pipeline-graph";
import { hit } from "@/test/fixtures/analysis";
import { json } from "@/test/fixtures/auth";
import { detail } from "@/test/fixtures/project";
import { rec, recommendVocabulary } from "@/test/fixtures/recommendation";
import rules from "@/test/fixtures/pipeline-rules.json";
import { renderWithClient } from "@/test/render";

let answer = () => json(rec());
let tested = () => json(testAnswer());
let stored = detail();
const sent: unknown[] = [];

function testAnswer(over: object = {}) {
  return {
    project_id: "p1",
    query: "What is clause 4?",
    status: "ok",
    notes: [],
    retrieval: {
      method: "hybrid",
      results: [hit({ chunk_id: "c1", filename: "terms.md", text: "Clause" })],
    },
    rerank: null,
    context_chunk_ids: ["c1"],
    answer: {
      status: "ok",
      text: "Thirty days [1]",
      citations: [{ index: 1, chunk_id: "c1", filename: "terms.md" }],
      provider: "fake",
      error: null,
      notes: [],
    },
    judge: {
      status: "ok",
      verdict: "good",
      relevance: 4,
      faithfulness: 5,
      completeness: 3,
      provider: "fake",
      error: null,
    },
    index: { total_chunks: 1, embedded_chunks: 1 },
    trace: { total_ms: 3, tokens: 0, cost_usd: null, stages: [] },
    total_cost_usd: null,
    ...over,
  };
}

beforeEach(() => {
  answer = () => json(rec());
  tested = () => json(testAnswer());
  stored = detail();
  sent.length = 0;
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (pathname.endsWith("/recommend")) {
      sent.push(await request.json());
      return answer();
    }
    if (pathname.endsWith("/pipeline-test")) {
      sent.push(await request.json());
      return tested();
    }
    if (pathname.endsWith("/sample-queries")) {
      return json({ queries: [{ query: "What is clause 4?", source: "x" }] });
    }
    if (pathname.endsWith("/jobs")) return json({ items: [], total: 0 });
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
      <TesterPanel />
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

describe("the question tester", () => {
  async function ask() {
    stored = detail({ total_chunks: 1 });
    open(buildLinearGraph({ reranker: null }));
    press("Test a question");
    const chip = await screen.findByRole("button", {
      name: "What is clause 4?",
    });
    await waitFor(() => expect(chip).toBeEnabled());
    fireEvent.click(chip);
  }

  it("asks a sample question and shows the answer, its file and the judge", async () => {
    await ask();
    expect(await screen.findByText("Thirty days [1]")).toBeInTheDocument();
    expect(screen.getByText(/\(cited\)/)).toHaveTextContent(
      "[1] terms.md (cited)",
    );
    expect(screen.getByRole("region", { name: "Judge" })).toHaveTextContent(
      "Relevance 4 of 5, faithfulness 5 of 5, completeness 3 of 5",
    );
    expect(screen.getAllByText("Offline stub model")).toHaveLength(2);
    expect(screen.getByText("Cost of this test: Not available")).toBeVisible();
    expect(sent[0]).toMatchObject({
      query: "What is clause 4?",
      config: { retrieval: { method: "hybrid" }, rerank: {} },
    });
  });

  it("shows a failed answer's error and no judge scores", async () => {
    const good = testAnswer();
    tested = () =>
      json(
        testAnswer({
          answer: {
            ...good.answer,
            status: "failed",
            text: "",
            citations: [],
            error: "Model down",
          },
          judge: {
            ...good.judge,
            status: "judge_failed",
            verdict: null,
            relevance: null,
            error: "Not JSON",
          },
        }),
      );
    await ask();
    expect(await screen.findByText(/Model down/)).toBeInTheDocument();
    const judge = screen.getByRole("region", { name: "Judge" });
    expect(judge).toHaveTextContent("Judge failed");
    expect(judge).toHaveTextContent("Not JSON");
    expect(judge).not.toHaveTextContent("of 5");
  });

  it("shows the server's refusal as it is", async () => {
    tested = () =>
      json({ error: { code: "RATE_LIMITED", message: "Daily cap" } }, 429);
    await ask();
    expect(await screen.findByRole("alert")).toHaveTextContent("Daily cap");
  });

  it("does not ask a project with no chunks", async () => {
    stored = detail();
    open(buildLinearGraph({}));
    press("Test a question");
    expect(
      await screen.findByText(/no chunks yet/),
    ).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Test question"), {
      target: { value: "Anything?" },
    });
    expect(screen.getByRole("button", { name: "Ask" })).toBeDisabled();
  });
});
