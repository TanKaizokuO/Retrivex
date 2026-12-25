// covers: F-UI-27, F-UI-28, F-UI-30, F-UI-31
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Activity, StrictMode, useSyncExternalStore } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Visualizer } from "@/components/visualizer/visualizer";
import { toast } from "@/components/ui/toast";
import { failure, json } from "@/test/fixtures/auth";
import { FakeEventSource } from "@/test/fixtures/project";
import {
  DOC,
  documentDetail,
  OTHER,
  previewOf,
  storedChunks,
  visualizerServer,
} from "@/test/fixtures/visualizer";
import { renderWithClient } from "@/test/render";

// The URL as Next gives it: `push` and `replace` change what `useSearchParams` returns.
const nav = vi.hoisted(() => {
  const listeners = new Set<() => void>();
  const state = {
    path: "/visualizer",
    search: new URLSearchParams(),
    visited: [] as string[],
    listeners,
    go(url: string) {
      state.visited.push(url);
      state.path = url.split("?")[0];
      state.search = new URLSearchParams(url.split("?")[1] ?? "");
      listeners.forEach((listener) => listener());
    },
  };
  return state;
});
vi.mock("next/navigation", () => {
  const router = {
    push: (url: string) => nav.go(url),
    replace: (url: string) => nav.go(url),
  };
  return {
    useRouter: () => router,
    usePathname: () => useSyncExternalStore(subscribe, () => nav.path),
    useSearchParams: () => useSyncExternalStore(subscribe, () => nav.search),
  };
  function subscribe(listener: () => void) {
    nav.listeners.add(listener);
    return () => nav.listeners.delete(listener);
  }
});
vi.mock("@/components/ui/toast", () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));
const features = vi.hoisted(() => ({ BUILDER_READY: false }));
vi.mock("@/lib/features", () => features);

let server = visualizerServer();

beforeEach(() => {
  server = visualizerServer();
  features.BUILDER_READY = false;
  nav.path = "/visualizer";
  nav.search = new URLSearchParams();
  nav.visited = [];
  FakeEventSource.all = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((request: Request) => server.fetch(request)),
  );
  vi.stubGlobal("EventSource", FakeEventSource);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

function open(query = `documentId=${DOC}`, strict = false) {
  nav.search = new URLSearchParams(query);
  const ui = <Visualizer />;
  renderWithClient(strict ? <StrictMode>{ui}</StrictMode> : ui);
  return userEvent.setup();
}

const runButton = () => screen.findByRole("button", { name: "Run chunking" });

async function ready() {
  await screen.findByTestId("chunk-text");
  return runButton();
}

const text = () => screen.getByTestId("chunk-text");
const spans = () => [...text().querySelectorAll<HTMLElement>("[data-chunks]")];
const size = (value: string) =>
  fireEvent.change(screen.getByLabelText("Chunk size (characters)"), {
    target: { value },
  });
const previews = () => server.count("POST /preview/chunking");

/** Previews that answer when told to. */
function holdPreviews() {
  const held: { answer: (body: unknown) => void; signal: AbortSignal }[] = [];
  server.preview = (_body, signal) =>
    new Promise<Response>((resolve) => {
      held.push({ answer: (body) => resolve(json(body)), signal });
    });
  return held;
}

describe("the config panel", () => {
  it("offers the nine chunkers and no recommender entry", async () => {
    open("");
    const method = await screen.findByLabelText("Method");
    const options = within(method)
      .getAllByRole("option")
      .map((option) => option.textContent);
    expect(options).toHaveLength(9);
    expect(options).not.toContain("Parent child");
    expect(await screen.findByText("Choose a document")).toBeVisible();
    expect(await runButton()).toBeDisabled();
  });

  it("shows only the settings of the method", async () => {
    const actor = open();
    await ready();
    expect(screen.getByLabelText("Overlap (characters)")).toHaveValue(50);
    await actor.selectOptions(screen.getByLabelText("Method"), "semantic");
    expect(screen.getByLabelText("Breakpoint percentile")).toHaveValue(90);
    expect(screen.queryByLabelText("Overlap (characters)")).toBeNull();
    await actor.selectOptions(screen.getByLabelText("Method"), "contextual");
    expect(screen.getByLabelText("Base method")).toHaveValue("recursive");
  });

  it("blocks a run on an overlap over half the size", async () => {
    open();
    const run = await ready();
    size("90");
    expect(screen.getByText("Use at most half the size (45)")).toBeVisible();
    expect(run).toBeDisabled();
    fireEvent.click(run);
    expect(previews()).toBe(0);
  });
});

describe("a preview", () => {
  it("is asked for the document, coloured and announced", async () => {
    server.documents[DOC] = documentDetail("😀 one two\r\nthree e\u0301 four");
    const actor = open(`documentId=${DOC}&size=32&overlap=0`);
    const run = await ready();
    await actor.click(run);
    await waitFor(() => expect(spans()).toHaveLength(1));
    expect(server.previews).toEqual([
      {
        document_id: DOC,
        config: { method: "recursive", chunk_size: 32, overlap: 0 },
      },
    ]);
    expect(text().textContent).toBe("😀 one two\r\nthree e\u0301 four");
    expect(toast.success).toHaveBeenCalledWith(
      expect.stringMatching(/^1 chunk in .*, including the network$/),
    );
    await actor.click(spans()[0]);
    expect(screen.getByText("Chunk 1 of 1")).toBeVisible();
    expect(
      screen.queryByRole("group", { name: "Chunks at this place" }),
    ).toBeNull();
    expect(screen.getByText("about 6")).toBeVisible();
  });

  it("shows only the newest request, even when an older one answers last", async () => {
    const held = holdPreviews();
    const actor = open();
    const run = await ready();
    await actor.click(run);
    await waitFor(() => expect(held).toHaveLength(1));
    size("128");
    await actor.click(run);
    await waitFor(() => expect(held).toHaveLength(2));
    expect(held[0].signal.aborted).toBe(true);

    const source = "alpha beta gamma delta";
    await act(async () => held[1].answer(previewOf(source, 11)));
    await waitFor(() => expect(spans()).toHaveLength(2));
    await act(async () => held[0].answer(previewOf(source, 5)));
    expect(spans()).toHaveLength(2);
    expect(toast.success).toHaveBeenCalledTimes(1);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("drops chunks and selection when a setting changes", async () => {
    const actor = open();
    await actor.click(await ready());
    await waitFor(() => expect(spans()).toHaveLength(1));
    await actor.click(spans()[0]);
    expect(screen.getByText("Chunk 1 selected")).toBeVisible();
    size("128");
    expect(spans()).toHaveLength(0);
    expect(screen.getByText("No chunk selected")).toBeVisible();
    expect(
      screen.getByText("Run chunking to see chunks with these settings."),
    ).toBeVisible();
  });

  it("clears the old chunks and shows the message when it fails", async () => {
    const actor = open();
    const run = await ready();
    await actor.click(run);
    await waitFor(() => expect(spans()).toHaveLength(1));
    server.preview = () => failure(429, "RATE_LIMITED", "Too many model calls");
    await actor.click(run);
    expect(await screen.findByText("Too many model calls")).toBeVisible();
    expect(spans()).toHaveLength(0);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("does not show chunks that do not fit the text", async () => {
    server.preview = () => json(previewOf("other text altogether", 5));
    const actor = open();
    await actor.click(await ready());
    expect(await screen.findByText(/do not fit the text/)).toBeVisible();
    expect(spans()).toHaveLength(0);
  });

  it("lists the chunks of an overlap and selects by keyboard", async () => {
    const source = "alpha beta gamma delta";
    server.preview = () =>
      json({
        ...previewOf(source, 99),
        chunks: [
          {
            id: "preview_0",
            text: source.slice(0, 13),
            start: 0,
            end: 13,
            metadata: {},
          },
          {
            id: "preview_1",
            text: source.slice(6),
            start: 6,
            end: 22,
            metadata: {
              context: "About letters",
              context_source: "deterministic",
              context_provider: "fake",
              embed_text: "x",
            },
          },
        ],
      });
    const actor = open();
    await actor.click(await ready());
    await waitFor(() => expect(spans()).toHaveLength(3));
    expect(spans()[1]).toHaveAttribute("title", "In chunks 1 and 2");
    // One tab stop in the text; the arrows move in it.
    const stops = () => spans().filter((span) => span.tabIndex === 0);
    expect(stops()).toEqual([spans()[0]]);
    act(() => spans()[0].focus());
    await actor.keyboard("{ArrowRight}{Enter}");
    const list = screen.getByRole("group", { name: "Chunks at this place" });
    expect(within(list).getAllByRole("button")).toHaveLength(2);
    expect(within(list).getAllByRole("button")[0]).toHaveFocus();
    await actor.keyboard("{Tab}{Enter}");
    expect(screen.getByText("Chunk 2 of 2")).toBeVisible();
    expect(screen.getByText("About letters")).toBeVisible();
    expect(screen.getByText("Stub LLM")).toBeDefined();
    expect(screen.queryByText("embed_text")).toBeNull();
    await actor.keyboard("{Escape}");
    expect(spans()[1]).toHaveFocus();

    await actor.click(screen.getByRole("button", { name: "Previous" }));
    expect(screen.getByText("Chunk 1 of 2")).toBeVisible();
  });
});

describe("autorun", () => {
  it("runs once, also with effects run twice, and leaves the URL", async () => {
    open(`documentId=${DOC}&method=fixed&autorun=1`, true);
    await waitFor(() => expect(spans()).toHaveLength(1));
    expect(previews()).toBe(1);
    expect(nav.visited).toEqual([`/visualizer?documentId=${DOC}&method=fixed`]);
  });

  it("waits for the text to be extracted", async () => {
    server.documents[DOC] = documentDetail(null, { status: "processing" });
    open(`documentId=${DOC}&autorun=1`);
    expect(await screen.findByText(/still being extracted/)).toBeVisible();
    expect(previews()).toBe(0);
    expect(nav.visited).toEqual([]);
  });

  it("never runs a method that can call a model", async () => {
    open(`documentId=${DOC}&method=contextual&autorun=1`);
    expect(await screen.findByText(/can call a model/)).toBeVisible();
    expect(previews()).toBe(0);
    expect(nav.visited).toHaveLength(1);
    size("128");
    expect(screen.queryByText(/can call a model/)).toBeNull();
  });
});

// What Next does with a page that is left and returned to: it is hidden, then shown again.
describe("leaving the page and returning", () => {
  function hideable() {
    nav.search = new URLSearchParams(`documentId=${DOC}&autorun=1`);
    const page = (mode: "visible" | "hidden") => (
      <Activity mode={mode}>
        <Visualizer />
      </Activity>
    );
    const view = renderWithClient(page("visible"));
    return async (mode: "visible" | "hidden") => {
      await act(async () => view.rerender(page(mode)));
    };
  }

  it("does not run autorun again and keeps the answer", async () => {
    const show = hideable();
    await waitFor(() => expect(spans()).toHaveLength(1));
    await show("hidden");
    await show("visible");
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(spans()).toHaveLength(1);
    expect(previews()).toBe(1);
  });

  it("keeps the answer while another page's params are in the URL", async () => {
    const show = hideable();
    await waitFor(() => expect(spans()).toHaveLength(1));
    await show("hidden");
    act(() => nav.go("/projects"));
    act(() => nav.go(`/visualizer?documentId=${DOC}`));
    await show("visible");
    expect(spans()).toHaveLength(1);
    expect(previews()).toBe(1);
  });

  it("drops a request that is out, without an error", async () => {
    const held = holdPreviews();
    const show = hideable();
    await waitFor(() => expect(held).toHaveLength(1));
    await show("hidden");
    expect(held[0].signal.aborted).toBe(true);
    await show("visible");
    await act(async () => held[0].answer(previewOf("alpha", 5)));
    expect(spans()).toHaveLength(0);
    expect(previews()).toBe(1);
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(await runButton()).not.toHaveAttribute("aria-busy");
  });
});

describe("the document", () => {
  it("falls back on bad link values with a notice", async () => {
    open("documentId=nope&size=9&method=agentic");
    expect(await screen.findByText(/document id is not valid/)).toBeVisible();
    expect(screen.getByText(/size is not a whole number/)).toBeVisible();
    expect(screen.getByText(/not a chunking method/)).toBeVisible();
    expect(screen.getByLabelText("Method")).toHaveValue("recursive");
    expect(screen.getByLabelText("Chunk size (characters)")).toHaveValue(512);
    expect(server.requests.join()).not.toContain("nope");
  });

  it("says that it is not there", async () => {
    open(`documentId=${OTHER}`);
    expect(
      await screen.findByRole("heading", { name: "Document not found" }),
    ).toBeVisible();
  });

  it("shows why there is no text", async () => {
    server.documents[DOC] = documentDetail(null, {
      status: "failed",
      error: "The PDF has no text layer",
    });
    open();
    expect(await screen.findByText(/The PDF has no text layer/)).toBeVisible();
    expect(screen.queryByTestId("chunk-text")).toBeNull();
    expect(await runButton()).toBeDisabled();
  });

  it("keeps nothing of the document before", async () => {
    server.documents[OTHER] = documentDetail("zeta", {
      id: OTHER,
      original_filename: "b.txt",
    });
    const actor = open();
    await actor.click(await ready());
    await waitFor(() => expect(spans()).toHaveLength(1));
    await actor.selectOptions(
      screen.getByRole("combobox", { name: "Document" }),
      OTHER,
    );
    await waitFor(() => expect(text().textContent).toBe("zeta"));
    expect(spans()).toHaveLength(0);
    expect(nav.visited.at(-1)).toBe(`/visualizer?documentId=${OTHER}`);
  });

  it("shows stored chunks and says how they differ from the panel", async () => {
    const source = "alpha beta gamma delta ".repeat(40);
    server.documents[DOC] = documentDetail(source, { chunk_count: 184 });
    server.stored = storedChunks(source, 5);
    const actor = open();
    await ready();
    await waitFor(() => expect(spans()).toHaveLength(184));
    expect(server.count(`GET /documents/${DOC}/chunks`)).toBe(2);
    expect(
      screen.getByText(/Stored chunks, made with Recursive, 5 characters/),
    ).toBeVisible();
    expect(screen.getByText(/other settings than these chunks/)).toBeVisible();
    await actor.click(spans()[0]);
    // The same estimate as for a preview. The stored count (3 here) is words, not tokens.
    expect(screen.getByText("about 2")).toBeVisible();
    expect(screen.queryByText("3")).toBeNull();
    expect(previews()).toBe(0);
  });
});

describe("a long document", () => {
  const long = "word ".repeat(40_001);

  it("cannot be run outside a project", async () => {
    server.documents[DOC] = documentDetail(long, { project_id: null });
    open();
    expect(await screen.findByText(/is in no project/)).toBeVisible();
    expect(await runButton()).toBeDisabled();
  });

  it("is chunked with its project, after asking", async () => {
    server.documents[DOC] = documentDetail(long);
    const actor = open(`documentId=${DOC}&autorun=1`);
    expect(await screen.findByText(/only chunked when you ask/)).toBeVisible();
    await actor.click(await runButton());
    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveTextContent("every document in the project");
    expect(server.bodies).toEqual([]);
    await actor.click(
      within(dialog).getByRole("button", { name: "Chunk the project" }),
    );
    await screen.findByRole("progressbar", { name: "Chunking the project" });
    expect(server.bodies).toEqual([
      {
        config: { method: "recursive", chunk_size: 512, overlap: 50 },
        force: false,
      },
    ]);
    expect(previews()).toBe(0);

    server.documents[DOC] = documentDetail(long, { chunk_count: 101 });
    server.stored = storedChunks(long.slice(0, 505), 5);
    act(() =>
      FakeEventSource.latest.emit("completed", {
        status: "completed",
        result: {
          status: "completed",
          total_chunks: 101,
          embedded_chunks: 101,
          embedding_model: "retrivex-hash-384",
          provider: "retrivex",
          truncated_chunks: 0,
          files: [],
          embedding: { failed: 0, failures: [] },
        },
      }),
    );
    await waitFor(() => expect(spans()).toHaveLength(101));
    expect(screen.getByText("The project run made 101 chunks.")).toBeVisible();
    expect(screen.queryByText(/only chunked when you ask/)).toBeNull();
    // Only the first part of a long text is in the page.
    expect(text().textContent).toHaveLength(50_000);
    await actor.click(screen.getByRole("button", { name: "Next part" }));
    expect(spans()).toHaveLength(0);
    // A chunk chosen by number brings its part back.
    fireEvent.change(screen.getByLabelText("Chunk number, 1 to 101"), {
      target: { value: "101" },
    });
    expect(text().querySelector("[data-selected]")).toHaveTextContent("word");
  });
});

describe("the time of a project run", () => {
  it.each([
    [
      "from the job's own times",
      {
        started_at: "2026-01-02T03:04:05.000Z",
        finished_at: "2026-01-02T03:04:07.500Z",
      },
      "Project chunked: 3 chunks in 2.5 s",
    ],
    [
      "left out when the job has none",
      { started_at: null, finished_at: null },
      "Project chunked: 3 chunks",
    ],
    ["left out when the job is gone", null, "Project chunked: 3 chunks"],
  ])("is %s", async (_name, record, message) => {
    server.documents[DOC] = documentDetail("word ".repeat(40_001));
    server.job = record;
    const actor = open();
    await screen.findByText(/A preview takes at most/);
    await actor.click(await runButton());
    await actor.click(
      screen.getByRole("button", { name: "Chunk the project" }),
    );
    await screen.findByRole("progressbar", { name: "Chunking the project" });
    act(() =>
      FakeEventSource.latest.emit("completed", {
        status: "completed",
        result: {
          status: "completed",
          total_chunks: 3,
          embedded_chunks: 3,
          embedding_model: "retrivex-hash-384",
          provider: "retrivex",
          truncated_chunks: 0,
          files: [],
          embedding: { failed: 0, failures: [] },
        },
      }),
    );
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith(message));
  });
});

describe("a project whose running jobs cannot be looked up", () => {
  it("is not chunked until they can", async () => {
    server.documents[DOC] = documentDetail("word ".repeat(40_001));
    const answer = server.fetch;
    let broken = true;
    server.fetch = async (request) =>
      broken && new URL(request.url).pathname.endsWith("/jobs")
        ? failure(500, "INTERNAL", "It broke")
        : answer(request);
    const actor = open();
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect(await runButton()).toBeDisabled();
    broken = false;
    await actor.click(retry);
    await waitFor(async () => expect(await runButton()).toBeEnabled());
  });
});

describe("a project that is already being chunked", () => {
  it("is followed instead, without an error", async () => {
    server.documents[DOC] = documentDetail("word ".repeat(40_001));
    const answer = server.fetch;
    server.fetch = async (request) =>
      new URL(request.url).pathname.endsWith("/projects/p1/chunk")
        ? json(
            {
              error: {
                code: "CONFLICT",
                message: "Chunking is already running",
                request_id: "req-1",
                details: { id: "job-9" },
              },
            },
            409,
          )
        : answer(request);
    const actor = open();
    await screen.findByText(/A preview takes at most/);
    await actor.click(await runButton());
    await actor.click(
      screen.getByRole("button", { name: "Chunk the project" }),
    );
    expect(
      await screen.findByText("Chunking is already running."),
    ).toBeVisible();
    expect(
      screen.getByRole("progressbar", { name: "Running job" }),
    ).toBeVisible();
    expect(toast.error).not.toHaveBeenCalled();
  });
});

describe("Build pipeline", () => {
  it("is not there before the builder is", async () => {
    open();
    await ready();
    expect(screen.queryByRole("button", { name: "Build pipeline" })).toBeNull();
  });

  it("posts the document and the same config, without a reranker", async () => {
    features.BUILDER_READY = true;
    const actor = open(`documentId=${DOC}&method=sentence&size=256&overlap=32`);
    await ready();
    await actor.click(screen.getByRole("button", { name: "Build pipeline" }));
    await waitFor(() => expect(nav.visited).toContain("/pipelines/pipe-1"));
    const body = server.bodies[0] as {
      nodes: { type: string; config: unknown }[];
    };
    expect(body).toMatchObject({
      name: "a.txt pipeline",
      project_id: "p1",
      settings: { origin: { kind: "visualizer", ref: DOC } },
    });
    expect(body.nodes.map((node) => node.type)).not.toContain("reranker");
    expect(body.nodes[0].config).toEqual({
      mode: "documents",
      document_ids: [DOC],
    });
    expect(body.nodes[1].config).toEqual({
      primary: "sentence",
      chunk_size: 256,
      overlap: 32,
    });
  });
});
