// covers: F-UI-14
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Project } from "@/components/project/project-view";
import type { ProjectAnalysis } from "@/lib/api/types";
import { failure, json } from "@/test/fixtures/auth";
import {
  chunkResult,
  chunkSettings,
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
    chunk_settings: [chunkSettings()],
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

/** The text of the line that says what is stored or asked for. */
const line = (label: RegExp) => screen.getByText(label).closest("p");

/** `chunked()`, with a later run that asked for `saved` but left the chunks as they were. */
const askedFor = (saved: Record<string, unknown>) => ({
  ...chunked(),
  corpus_config: {
    chunking: { method: "recursive", chunk_size: 512, overlap: 50, ...saved },
    embedding_model: "retrivex-hash-384",
  },
});

describe("what is current", () => {
  it("is what the chunks were made with, not what was last asked for", async () => {
    server.project = askedFor({ chunk_size: 900 });
    const { actor, run } = await panel();
    expect(line(/Current chunks:/)).toHaveTextContent(
      "Recursive, 512 characters, overlap 50",
    );
    expect(line(/Last run asked for:/)).toHaveTextContent(
      "Recursive, 900 characters, overlap 50",
    );
    // The form holds what was asked for, which would replace the chunks.
    await actor.click(run);
    expect(await screen.findByRole("alertdialog")).toBeInTheDocument();
    expect(server.count("POST /projects/p1/chunk")).toBe(0);
  });

  it("starts at once when the form is what the chunks hold", async () => {
    server.project = chunked();
    const { actor, run } = await panel();
    expect(screen.queryByText(/Last run asked for:/)).not.toBeInTheDocument();
    await actor.click(run);
    await screen.findByRole("progressbar", { name: "Chunking" });
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("shows files that were chunked differently, and asks", async () => {
    server.project = {
      ...chunked(),
      chunk_settings: [
        chunkSettings({ files: 2, chunks: 5 }),
        chunkSettings({ chunk_size: 900, chunks: 2 }),
      ],
    };
    const { actor, run } = await panel();
    const groups = within(
      screen.getByRole("list", { name: "Current chunks" }),
    ).getAllByRole("listitem");
    expect(groups.map((group) => group.textContent)).toEqual([
      "Recursive, 512 characters, overlap 50: 2 files",
      "Recursive, 900 characters, overlap 50: 1 file",
    ]);
    await actor.click(run);
    expect(await screen.findByRole("alertdialog")).toBeInTheDocument();
  });

  it("asks when the chunks do not record every setting", async () => {
    server.project = {
      ...chunked(),
      chunk_settings: [chunkSettings({ fully_recorded: false })],
    };
    const { actor, run } = await panel();
    await actor.click(run);
    expect(await screen.findByRole("alertdialog")).toHaveTextContent(
      "do not record every setting",
    );
    expect(server.count("POST /projects/p1/chunk")).toBe(0);
  });

  it("is said to be changing while a run is going", async () => {
    server.project = chunked();
    server.jobs = [job()];
    await panel();
    await screen.findByRole("progressbar", { name: "Chunking" });
    expect(line(/Current chunks:/)).toHaveTextContent("being replaced");
    expect(line(/Current chunks:/)).not.toHaveTextContent("512");
  });
});

describe("settings the form does not show", () => {
  it("are named when they are not the default", async () => {
    server.project = askedFor({ threshold: 0.4, min_chunk_size: 100 });
    await panel();
    expect(line(/Current chunks:/)).toHaveTextContent("also threshold 0.4");
    expect(line(/Current chunks:/)).not.toHaveTextContent("min chunk size");
  });

  it.each([
    [
      "another method is chosen",
      async (actor: ReturnType<typeof userEvent.setup>) => {
        await actor.selectOptions(screen.getByLabelText("Method"), "sentence");
      },
    ],
    [
      "the recommended settings are used",
      async (actor: ReturnType<typeof userEvent.setup>) => {
        await actor.click(
          screen.getByRole("button", { name: "Use recommended settings" }),
        );
      },
    ],
  ])("are not sent once %s", async (_name, change) => {
    server.project = {
      ...chunked(),
      analysis_result: {
        choices: {
          chunking: { method: "recursive", chunk_size: 800, overlap: 100 },
          retrieval: { strategy: "hybrid", augmentation: null },
          reranking: null,
          embedding_model: "retrivex-hash-384",
        },
      } as unknown as ProjectAnalysis,
    };
    const { actor, run } = await panel();
    await change(actor);
    await actor.click(run);
    await actor.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", {
        name: "Run chunking",
      }),
    );
    await screen.findByRole("progressbar", { name: "Chunking" });
    expect(server.bodies).toHaveLength(1);
    expect(server.bodies[0]).not.toHaveProperty("config.threshold");
  });
});

describe("the lookup of a running job", () => {
  it("finds it behind more than a page of other jobs", async () => {
    server.jobs = [
      // Newer jobs of other kinds and of other projects.
      ...Array.from({ length: 120 }, (_, n) =>
        job({ id: `doc-${n}`, kind: "document.process" }),
      ),
      ...Array.from({ length: 120 }, (_, n) =>
        job({ id: `other-${n}`, payload: { project_id: "p2" } }),
      ),
      job({ id: "mine" }),
    ];
    const { run } = await panel();
    await screen.findByRole("progressbar", { name: "Chunking" });
    expect(FakeEventSource.latest.url).toBe("/api/v1/jobs/mine/events");
    expect(run).toBeDisabled();
  });

  it("is said to have failed, and allows no run until it is known", async () => {
    server.refuse["GET /jobs"] = () => failure(500, "INTERNAL", "It broke");
    const { run, actor } = await panel();
    const card = within(screen.getByRole("region", { name: "Chunking" }));
    const retry = await card.findByRole("button", { name: "Retry" });
    expect(
      card.getByText(/Could not check whether a run is already going/),
    ).toBeInTheDocument();
    expect(run).toBeDisabled();
    delete server.refuse["GET /jobs"];
    await actor.click(retry);
    await waitFor(() => expect(run).toBeEnabled());
    expect(card.queryByText(/Could not check/)).not.toBeInTheDocument();
  });
});
