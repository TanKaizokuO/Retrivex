// covers: F-QRY-03, F-UI-55, F-EVL-11
/** Review F3b, the tester: findings 1, 2, 5, 7 and 8. */
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BuilderContext, type BuilderEnv } from "@/components/builder/context";
import { RetrievalCheck } from "@/components/builder/retrieval-check";
import { createBuilderStore } from "@/components/builder/store";
import { TesterPanel } from "@/components/builder/tester-panel";
import type { PipelineGraph } from "@/lib/pipeline-graph";
import { hit } from "@/test/fixtures/analysis";
import { json } from "@/test/fixtures/auth";
import { detail } from "@/test/fixtures/project";
import { recommendVocabulary } from "@/test/fixtures/recommendation";
import rules from "@/test/fixtures/pipeline-rules.json";
import { renderWithClient } from "@/test/render";

vi.mock("@/components/job-progress", () => ({
  JobProgress: ({
    jobId,
    onDone,
  }: {
    jobId: string;
    onDone: (job: object) => void;
  }) => (
    <button
      onClick={() =>
        onDone({ jobId, status: "failed", error: "First check", result: null })
      }
    >
      finish
    </button>
  ),
}));

const sent: { config: Record<string, Record<string, unknown>> }[] = [];
let retrieval: object;
let checks: Response[] = [];

const answer = () => ({
  project_id: "p1",
  query: "What is clause 4?",
  status: "ok",
  notes: [],
  retrieval: {
    method: "semantic",
    augmentation: null,
    results: [
      hit({ chunk_id: "c1", score: 1, scores: { vector: 0.42 } }),
      hit({ chunk_id: "c2", score: 0, scores: { vector: 0.2 } }),
    ],
    ...retrieval,
  },
  rerank: null,
  context_chunk_ids: [],
  answer: {
    status: "ok",
    text: "Thirty days",
    citations: [],
    provider: "fake",
    error: null,
    notes: [],
  },
  judge: { status: "skipped", provider: null, error: "off", verdict: null },
  index: { total_chunks: 2, embedded_chunks: 2 },
  trace: { total_ms: 3, tokens: 0, cost_usd: null, stages: [] },
  total_cost_usd: null,
});

beforeEach(() => {
  sent.length = 0;
  retrieval = {};
  checks = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (pathname.endsWith("/pipeline-test")) {
      sent.push(await request.json());
      return json(answer());
    }
    if (pathname.endsWith("/validate")) return checks.shift()!;
    if (pathname.endsWith("/sample-queries")) {
      return json({ queries: [{ query: "What is clause 4?", source: "x" }] });
    }
    if (pathname.endsWith("/jobs")) return json({ items: [], total: 0 });
    return json(detail({ total_chunks: 2 }));
  });
});
afterEach(() => vi.unstubAllGlobals());

function graph(
  nodes: [string, string, object?][],
  ...edges: string[]
): PipelineGraph {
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
    settings: {},
  } as unknown as PipelineGraph;
}

/** Two branches whose nodes are listed crosswise. */
const branches = () =>
  graph(
    [
      ["source-1", "source"],
      ["chunker-1", "chunker"],
      ["embedder-1", "embedder"],
      ["store-1", "vector_store"],
      ["retriever-1", "retriever", { primary: "semantic" }],
      ["retriever-2", "retriever", { primary: "keyword" }],
      ["reranker-2", "reranker", { primary: "bm25", top_k: 2 }],
      ["reranker-1", "reranker", { primary: "bm25", top_k: 4 }],
      ["generator-2", "generator", { temperature: 0.9 }],
      ["generator-1", "generator", { temperature: 0.1 }],
    ],
    "source-1>chunker-1",
    "chunker-1>embedder-1",
    "embedder-1>store-1",
    "store-1>retriever-1",
    "store-1>retriever-2",
    "retriever-1>reranker-1",
    "reranker-1>generator-1",
    "retriever-2>reranker-2",
    "reranker-2>generator-2",
  );

const single = (source: object = {}) =>
  graph(
    [
      ["source-1", "source", source],
      ["retriever-1", "retriever", { primary: "semantic" }],
      ["generator-1", "generator"],
    ],
    "source-1>retriever-1",
    "retriever-1>generator-1",
  );

async function open(pipeline: PipelineGraph) {
  const store = createBuilderStore({
    id: "p",
    name: "Mine",
    project_id: "p1",
    ...pipeline,
  });
  const env: BuilderEnv = {
    store,
    rules,
    vocabulary: recommendVocabulary(),
    openGuide: () => {},
  };
  renderWithClient(
    <BuilderContext value={env}>
      <TesterPanel />
    </BuilderContext>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Test a question" }));
  await screen.findByRole("button", { name: "What is clause 4?" });
  return store;
}

async function ask() {
  const sample = screen.getByRole("button", { name: "What is clause 4?" });
  await waitFor(() => expect(sample).toBeEnabled());
  fireEvent.click(sample);
  await screen.findByText("Thirty days");
}

describe("a canvas with two retrievers", () => {
  it("tests one connected path, and the answer names it", async () => {
    await open(branches());
    await ask();
    expect(sent[0].config.retrieval.method).toBe("semantic");
    expect(sent[0].config.rerank.top_k).toBe(4);
    expect(sent[0].config.generation.temperature).toBe(0.1);
    expect(screen.getByTestId("tested-path")).toHaveTextContent(
      "Tested: Retriever 1 (Semantic), Reranker 2, Generator 2",
    );
  });

  it("tests the path that is picked", async () => {
    await open(branches());
    const select = screen.getByLabelText("Path to test");
    fireEvent.change(select, { target: { value: "retriever-2" } });
    await ask();
    expect(sent[0].config.retrieval.method).toBe("keyword");
    expect(sent[0].config.rerank.top_k).toBe(2);
    expect(sent[0].config.generation.temperature).toBe(0.9);
    fireEvent.change(select, { target: { value: "retriever-1" } });
    // The answer is about the other path now, and still says so.
    expect(screen.getByTestId("tested-path")).toHaveTextContent("Retriever 2");
    expect(
      screen.getByText("The pipeline changed since this answer."),
    ).toBeInTheDocument();
  });

  it("offers no choice for one retriever", async () => {
    await open(single());
    expect(screen.queryByLabelText("Path to test")).toBeNull();
  });
});

describe("the reading of the scores", () => {
  it("reads the cosine similarity, not the score scaled to 1", async () => {
    await open(single());
    await ask();
    expect(screen.getByText(/Low similarity/)).toHaveTextContent("0.420");
  });

  it("says nothing about rank sums", async () => {
    retrieval = {
      augmentation: { kind: "multi_query", status: "ok" },
      results: [hit({ score: 0.03, scores: { rrf: 0.03 } })],
    };
    await open(single());
    await ask();
    expect(screen.queryByText(/Low similarity/)).toBeNull();
  });
});

describe("chosen documents with none chosen", () => {
  it("asks nothing and says what to do", async () => {
    const store = await open(
      single({ mode: "documents", document_ids: [] }),
    );
    expect(
      screen.getByText("Choose documents on the Source node."),
    ).toBeInTheDocument();
    const sample = screen.getByRole("button", { name: "What is clause 4?" });
    fireEvent.change(screen.getByLabelText("Test question"), {
      target: { value: "Why?" },
    });
    expect(sample).toBeDisabled();
    expect(screen.getByRole("button", { name: "Ask" })).toBeDisabled();
    fireEvent.submit(screen.getByLabelText("Test question").closest("form")!);
    expect(sent).toEqual([]);
    store
      .getState()
      .updateConfig("source-1", { mode: "documents", document_ids: ["d1"] });
    await ask();
    expect(sent[0].config.retrieval.filters).toEqual({ document_ids: ["d1"] });
  });
});

describe("a second retrieval check", () => {
  it("shows its refusal in place of the finished check", async () => {
    checks = [
      new Response(JSON.stringify({ job_id: "j1" }), {
        status: 202,
        headers: { "Content-Type": "application/json" },
      }),
      new Response(
        JSON.stringify({
          error: {
            code: "RATE_LIMIT_EXCEEDED",
            message: "Daily limit reached",
            details: {},
          },
        }),
        { status: 429, headers: { "Content-Type": "application/json" } },
      ),
    ];
    renderWithClient(<RetrievalCheck projectId="p1" />);
    const run = () => screen.getByRole("button", { name: "Run check" });
    await waitFor(() => expect(run()).toBeEnabled());
    fireEvent.click(run());
    fireEvent.click(await screen.findByRole("button", { name: "finish" }));
    expect(screen.getByText("First check")).toBeInTheDocument();
    fireEvent.click(run());
    expect(await screen.findByText("Daily limit reached")).toBeInTheDocument();
    expect(screen.queryByText("First check")).toBeNull();
  });
});
