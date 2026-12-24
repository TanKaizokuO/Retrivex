// covers: F-UI-14
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Project } from "@/components/project/project-view";
import type { ProjectAnalysis } from "@/lib/api/types";
import { json } from "@/test/fixtures/auth";
import {
  chunkResult,
  detail,
  FakeEventSource,
  job,
  projectServer,
} from "@/test/fixtures/project";
import { renderWithClient } from "@/test/render";

vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: vi.fn() }) }));
vi.mock("@/components/ui/toast", () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

let server = projectServer();

beforeEach(() => {
  server = projectServer();
  FakeEventSource.all = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((request: Request) => server.fetch(request)),
  );
  vi.stubGlobal("EventSource", FakeEventSource);
});

afterEach(() => vi.unstubAllGlobals());

const chunked = () =>
  detail({
    total_chunks: 7,
    corpus_config: {
      chunking: {
        method: "recursive",
        chunk_size: 512,
        overlap: 50,
        threshold: 0.4,
      },
      embedding_model: "retrivex-hash-384",
    },
  });

async function panel() {
  renderWithClient(<Project id="p1" />);
  const run = await screen.findByRole("button", { name: "Run chunking" });
  const actor = userEvent.setup();
  const fill = async (label: RegExp, value: string) => {
    const input = screen.getByLabelText(label);
    await actor.clear(input);
    await actor.type(input, value);
  };
  return { actor, run, fill };
}

const complete = (result: unknown) =>
  act(() =>
    FakeEventSource.latest.emit("completed", { status: "completed", result }),
  );

describe("the chunking panel", () => {
  it("blocks an overlap of the size or more", async () => {
    const { run, fill } = await panel();
    await fill(/Chunk size/, "200");
    await fill(/Overlap/, "200");
    expect(screen.getByText("Use at most half the size (100)")).toBeVisible();
    expect(run).toBeDisabled();
    await fill(/Overlap/, "100");
    expect(run).toBeEnabled();
    await fill(/Chunk size/, "31");
    expect(screen.getByText("Use a whole number from 32 to 8192")).toBeVisible();
    expect(run).toBeDisabled();
  });

  it("starts a run and shows what it did to each file", async () => {
    const { actor, run } = await panel();
    await actor.click(run);
    await screen.findByRole("progressbar", { name: "Chunking" });
    expect(run).toBeDisabled();
    expect(server.bodies).toEqual([
      {
        config: { method: "recursive", chunk_size: 512, overlap: 50 },
        embedding_model: "retrivex-hash-384",
        force: false,
      },
    ]);
    expect(FakeEventSource.latest.url).toBe("/api/v1/jobs/job-1/events");

    const before = server.count("GET /projects/p1");
    complete(
      chunkResult({
        status: "partial",
        files: [
          { filename: "ok.txt", chunks: 7, status: "done" },
          {
            filename: "bad.txt",
            chunks: 0,
            status: "chunking_failed",
            error: "No sentences found",
          },
        ],
      }),
    );
    expect(
      screen.getByText("Chunking finished with problems"),
    ).toBeInTheDocument();
    expect(screen.getByText("Offline hash embedder")).toBeInTheDocument();
    const table = screen.getByRole("table", { name: "Chunking result by file" });
    const [, first] = within(table).getAllByRole("row");
    expect(first).toHaveTextContent("bad.txtNo sentences found");
    expect(first).toHaveTextContent("Chunking failed");
    await waitFor(() =>
      expect(server.count("GET /projects/p1")).toBe(before + 1),
    );
  });

  it("asks before replacing chunks with other settings", async () => {
    server.project = chunked();
    const { actor, run, fill } = await panel();
    await fill(/Chunk size/, "600");
    await actor.click(run);
    const dialog = await screen.findByRole("alertdialog");
    expect(server.count("POST /projects/p1/chunk")).toBe(0);
    await actor.click(
      within(dialog).getByRole("button", { name: "Run chunking" }),
    );
    await screen.findByRole("progressbar", { name: "Chunking" });
    // Settings the form does not show are sent back as they were.
    expect(server.bodies).toMatchObject([
      { config: { chunk_size: 600, threshold: 0.4 } },
    ]);
  });

  it("attaches to the running job on a 409", async () => {
    server.refuse["POST /projects/p1/chunk"] = () =>
      json(
        {
          error: {
            code: "ALREADY_EXISTS",
            message: "A pipeline run for this project is already queued",
            request_id: "r",
            details: { reason: "index_busy", resource: "job", id: "job-9" },
          },
        },
        409,
      );
    const { actor, run } = await panel();
    await actor.click(run);
    await screen.findByRole("progressbar", { name: "Running job" });
    expect(FakeEventSource.latest.url).toBe("/api/v1/jobs/job-9/events");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("attaches to a run that was going when the page was loaded", async () => {
    server.jobs = [
      job({ id: "other", payload: { project_id: "p2" } }),
      job({ id: "mine", status: "queued" }),
    ];
    const { run } = await panel();
    await screen.findByRole("progressbar", { name: "Chunking" });
    expect(FakeEventSource.latest.url).toBe("/api/v1/jobs/mine/events");
    expect(run).toBeDisabled();
    server.jobs = [];
    complete(chunkResult());
    expect(screen.getByText("Chunking finished")).toBeInTheDocument();
    expect(run).toBeEnabled();
  });

  it("fills the form from the recommended choices", async () => {
    server.project = detail({
      ...chunked(),
      analysis_result: {
        choices: {
          chunking: { method: "sentence", chunk_size: 800, overlap: 100 },
          retrieval: { strategy: "hybrid", augmentation: null },
          reranking: null,
          embedding_model: "retrivex-hash-768",
        },
        // Not what the panel reads.
        recommended_config: { chunk_size: 111 },
        decision: { chunk_size: 222 },
      } as unknown as ProjectAnalysis,
    });
    const { actor } = await panel();
    expect(screen.getByText(/Recommended:/).parentElement).toHaveTextContent(
      "Sentence, 800 characters, overlap 100",
    );
    await actor.click(
      screen.getByRole("button", { name: "Use recommended settings" }),
    );
    expect(screen.getByLabelText("Method")).toHaveValue("sentence");
    expect(screen.getByLabelText(/Chunk size/)).toHaveValue(800);
    expect(screen.getByLabelText(/Overlap/)).toHaveValue(100);
    expect(screen.getByLabelText("Embedding model")).toHaveValue(
      "retrivex-hash-768",
    );
    expect(
      screen.queryByRole("button", { name: "Use recommended settings" }),
    ).not.toBeInTheDocument();
  });

  it("offers only what can be run", async () => {
    await panel();
    const options = (label: string) =>
      within(screen.getByLabelText(label))
        .getAllByRole("option")
        .map((option) => option.textContent);
    expect(options("Method")).toEqual(["Recursive", "Sentence"]);
    expect(options("Embedding model")).toEqual([
      "retrivex-hash-384",
      "retrivex-hash-768",
    ]);
  });
});
