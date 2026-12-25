// covers: F-UI-16
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { QueryPanel } from "@/components/project/query-panel";
import type { EnrichedQuery, ProjectDetail } from "@/lib/api/types";
import { hit, queryAnswer } from "@/test/fixtures/analysis";
import { failure, json } from "@/test/fixtures/auth";
import { detail, projectServer } from "@/test/fixtures/project";
import { renderWithClient } from "@/test/render";

const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("@/components/ui/toast", () => ({ toast: toasts }));

interface Sent {
  body: Record<string, unknown>;
  signal: AbortSignal;
  answer: (response: Response) => void;
}

let server = projectServer();
let sent: Sent[] = [];
/** Answers at once; null waits for `sent[n].answer`. */
let reply: ((query: string) => Response) | null;

beforeEach(() => {
  server = projectServer();
  sent = [];
  reply = (query) => json(queryAnswer(query));
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      if (!request.url.endsWith("/query/enriched")) {
        return server.fetch(request);
      }
      const body = (await request.clone().json()) as Record<string, unknown>;
      return new Promise<Response>((resolve) => {
        sent.push({ body, signal: request.signal, answer: resolve });
        if (reply) resolve(reply(String(body.query)));
      });
    }),
  );
});

afterEach(() => {
  vi.resetAllMocks();
  vi.unstubAllGlobals();
});

async function open(over: Partial<ProjectDetail> = {}) {
  const project = detail({
    total_chunks: 4,
    files: [
      { id: "d1", original_filename: "a.txt", status: "ready" },
      { id: "d2", original_filename: "b.txt", status: "ready" },
    ] as ProjectDetail["files"],
    ...over,
  });
  renderWithClient(<QueryPanel project={project} />);
  const box = await screen.findByLabelText("Question");
  await screen.findByRole("option", { name: "BM25" });
  return { box, actor: userEvent.setup() };
}

const results = () => screen.findByRole("region", { name: "Query results" });

describe("the query panel", () => {
  it("offers every registry strategy, unavailable ones disabled with why", async () => {
    await open();
    const options = within(screen.getByLabelText("Strategy")).getAllByRole(
      "option",
    );
    expect(options.map((option) => option.textContent)).toEqual([
      "Semantic",
      "Keyword",
      "Hybrid",
      "MMR",
      "HyDE",
      "Multi query",
      "Query expansion",
      "Self query (unavailable: Not built yet)",
    ]);
    expect(options.at(-1)).toBeDisabled();
    expect(screen.getByLabelText("Strategy")).toHaveValue("hybrid");
  });

  it("sends nothing for a blank question", async () => {
    const { box, actor } = await open();
    await actor.type(box, "   {Enter}");
    expect(screen.getByRole("button", { name: "Ask" })).toBeDisabled();
    expect(sent).toHaveLength(0);
  });

  it("asks all files on Enter", async () => {
    const { box, actor } = await open();
    await actor.type(box, "notice{Shift>}{Enter}{/Shift}period{Enter}");
    await results();
    expect(sent.map((request) => request.body)).toEqual([
      { query: "notice\nperiod", method: "hybrid", top_k: 5, alpha: 0.7 },
    ]);
  });

  it("limits the search to the files ticked", async () => {
    const { box, actor } = await open();
    await actor.click(screen.getByText("Search in: all files"));
    await actor.click(screen.getByRole("checkbox", { name: "b.txt" }));
    await actor.type(box, "x{Enter}");
    await results();
    expect(sent[0].body.filters).toEqual({ document_ids: ["d2"] });
  });

  it("counts what it sends and names the ticked files it leaves out", async () => {
    const a = { id: "d1", original_filename: "a.txt", status: "ready" };
    const b = { id: "d2", original_filename: "b.txt", status: "ready" };
    const holding = (...files: object[]) =>
      detail({ total_chunks: 4, files: files as ProjectDetail["files"] });
    const view = renderWithClient(<QueryPanel project={holding(a, b)} />);
    const box = await screen.findByLabelText("Question");
    await screen.findByRole("option", { name: "BM25" });
    const actor = userEvent.setup();
    await actor.click(screen.getByText("Search in: all files"));
    await actor.click(screen.getByRole("checkbox", { name: "a.txt" }));
    await actor.click(screen.getByRole("checkbox", { name: "b.txt" }));
    expect(screen.getByText("Search in: 2 of 2 files")).toBeInTheDocument();
    expect(screen.queryByText(/Left out/)).not.toBeInTheDocument();

    // One ticked file is removed.
    view.rerender(<QueryPanel project={holding(a)} />);
    expect(screen.getByText("Search in: 1 of 1 files")).toBeInTheDocument();
    expect(screen.getByText(/Left out/)).toHaveTextContent(
      "Left out, because removed or not ready: b.txt.",
    );
    await actor.type(box, "x{Enter}");
    await results();
    expect(sent[0].body.filters).toEqual({ document_ids: ["d1"] });

    // The other is being processed again: nothing is left, and that is not "all files".
    view.rerender(
      <QueryPanel project={holding({ ...a, status: "processing" })} />,
    );
    expect(screen.getByText(/Left out/)).toHaveTextContent("a.txt, b.txt");
    expect(screen.getByText("Search in: 0 of 0 files")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Ask" })).toBeDisabled();
    await actor.click(
      screen.getByRole("button", { name: "Search all files" }),
    );
    expect(screen.getByRole("button", { name: "Ask" })).toBeEnabled();
  });

  it("shows a rank fusion score as a plain number, never a percentage", async () => {
    const { box, actor } = await open();
    await actor.type(box, "x{Enter}");
    const region = await results();
    expect(region).toHaveTextContent("Ranking score 0.0164");
    expect(region).not.toHaveTextContent("%");
    expect(region).not.toHaveTextContent("Similarity");
    expect(region).toHaveTextContent("Offline hash embedder");
    // Text of a chunk stays text.
    expect(region).toHaveTextContent("<img src=x onerror=alert(1)>");
    expect(region.querySelector("img")).toBeNull();
    // An unknown cost is not zero.
    expect(
      within(region).getByRole("table", { name: "Stages of the query" }),
    ).toHaveTextContent("Not available");
  });

  it("shows a percentage and a band for the vector score only", async () => {
    reply = (query) =>
      json(
        queryAnswer(query, {
          results: [hit({ score: 0.82, scores: { vector: 0.82 } })],
        }),
      );
    const { box, actor } = await open();
    await actor.type(box, "x{Enter}");
    expect(await results()).toHaveTextContent("Similarity 82% (High)");
  });

  it("shows the notes of a degraded answer and marks the stub", async () => {
    reply = (query) =>
      json(
        queryAnswer(query, {
          status: "degraded",
          notes: ["Vector search did not run."],
          augmentation: {
            kind: "hyde",
            status: "ok",
            queries: ["A made up answer"],
            provider: "fake",
          } as EnrichedQuery["augmentation"],
        }),
      );
    const { box, actor } = await open();
    await actor.type(box, "x{Enter}");
    const region = await results();
    expect(region).toHaveTextContent("Degraded");
    expect(region).toHaveTextContent("Vector search did not run.");
    expect(region).toHaveTextContent("Stub LLM");
    expect(region).toHaveTextContent("A made up answer");
  });

  it("shows no score for a chunk the reranker did not score", async () => {
    reply = (query) =>
      json(
        queryAnswer(query, {
          rerank: {
            method: "llm_pointwise",
            implementation: "llm_pointwise",
            status: "partial",
            score_kind: "relevance",
            provider: "fake",
            candidates: 2,
            notes: [],
          } as unknown as EnrichedQuery["rerank"],
          results: [
            hit({ score: 8, scores: { rerank: 8 } }),
            hit({ chunk_id: "c2", rank: 2, score: 0.0164 }),
          ],
        }),
      );
    const { box, actor } = await open();
    await actor.type(box, "x{Enter}");
    const [first, second] = within(await results()).getAllByRole("listitem");
    expect(first).toHaveTextContent("Ranking score 8");
    expect(second).toHaveTextContent("Not scored by the reranker");
    expect(second).not.toHaveTextContent("Ranking score");
  });

  it("cannot send a combination the API refuses", async () => {
    const { box, actor } = await open();
    const rewrite = screen.getByLabelText("Query rewrite");
    await actor.selectOptions(rewrite, "hyde");
    await actor.selectOptions(screen.getByLabelText("Strategy"), "multi_query");
    expect(rewrite).toBeDisabled();
    expect(screen.queryByLabelText(/alpha/)).not.toBeInTheDocument();
    await actor.selectOptions(screen.getByLabelText("Reranker"), "bm25");
    await actor.type(box, "x{Enter}");
    await results();
    expect(sent[0].body).toEqual({
      query: "x",
      method: "multi_query",
      top_k: 20,
      rerank: { method: "bm25", parameters: {}, top_k: 5 },
    });
  });

  it("aborts the first question for a second, and keeps the newer answer", async () => {
    reply = null;
    const { box, actor } = await open();
    await actor.type(box, "one{Enter}");
    await waitFor(() => expect(sent).toHaveLength(1));
    await actor.clear(box);
    await actor.type(box, "two{Enter}");
    await waitFor(() => expect(sent).toHaveLength(2));
    expect(sent[0].signal.aborted).toBe(true);
    await act(async () => sent[1].answer(json(queryAnswer("two"))));
    await act(async () => sent[0].answer(json(queryAnswer("one"))));
    const region = await results();
    expect(region).toHaveTextContent("for “two”");
    expect(region).not.toHaveTextContent("for “one”");
    expect(toasts.error).not.toHaveBeenCalled();
  });

  it("keeps the question and the last answer when one is refused", async () => {
    const { box, actor } = await open();
    await actor.type(box, "one{Enter}");
    await results();
    reply = () => {
      const response = failure(429, "RATE_LIMITED", "Too many model calls");
      response.headers.set("Retry-After", "30");
      return response;
    };
    await actor.click(screen.getByRole("button", { name: "Ask" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Too many model calls");
    expect(alert).toHaveTextContent("Try again in 30 seconds.");
    expect(toasts.error.mock.calls[0][0].message).toBe(
      "Query failed: Too many model calls",
    );
    expect(box).toHaveValue("one");
    expect(await results()).toBeInTheDocument();
    expect(sent).toHaveLength(2);
    expect(window.location.search).toBe("");
  });

  it("waits for chunks", async () => {
    await open({ total_chunks: 0 });
    expect(screen.getByText(/Chunk the files first/)).toBeInTheDocument();
  });

  it("can be asked when the project is archived", async () => {
    const { box, actor } = await open({ status: "archived" });
    await actor.type(box, "x{Enter}");
    expect(await results()).toBeInTheDocument();
  });
});
