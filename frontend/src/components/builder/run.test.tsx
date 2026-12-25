// covers: F-UI-34, F-UI-56
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BuilderContext, type BuilderEnv } from "@/components/builder/context";
import { CHECK_DELAY, HealthBadge } from "@/components/builder/health-badge";
import { RunBar } from "@/components/builder/run-bar";
import { RunFooter } from "@/components/builder/run-footer";
import { createBuilderStore } from "@/components/builder/store";
import type { Vocabulary } from "@/lib/api/types";
import { buildLinearGraph } from "@/lib/pipeline-graph";
import { json } from "@/test/fixtures/auth";
import rules from "@/test/fixtures/pipeline-rules.json";
import { renderWithClient } from "@/test/render";

class Stream {
  static all: Stream[] = [];
  readyState = 1;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  private listeners = new Map<string, (event: Event) => void>();
  constructor(readonly url: string) {
    Stream.all.push(this);
  }
  addEventListener(name: string, listener: (event: Event) => void) {
    this.listeners.set(name, listener);
  }
  close() {
    this.readyState = 2;
  }
  emit(name: string, data: unknown) {
    this.listeners.get(name)?.(
      new MessageEvent(name, { data: JSON.stringify(data) }),
    );
  }
}

const issue = (code: string, message: string, node_id: string | null) => ({
  code,
  message,
  node_id,
  edge: null,
  field: null,
});
const report = (errors: object[] = [], warnings: object[] = []) => ({
  errors,
  warnings,
  valid: errors.length === 0,
  health: errors.length ? "red" : warnings.length ? "yellow" : "green",
  estimated_cost: null,
});

const record = (status: string, over: object = {}) => ({
  id: "r1",
  pipeline_id: "p",
  job_id: "j1",
  status,
  query: "What is it?",
  error: null,
  version: 3,
  total_cost_usd: 0,
  node_states: {},
  output: null,
  ...over,
});

let checked = report();
let run = record("running");
const posts: string[] = [];

beforeEach(() => {
  Stream.all = [];
  posts.length = 0;
  checked = report();
  run = record("running");
  vi.stubGlobal("EventSource", Stream);
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (request.method === "POST") posts.push(pathname);
    if (pathname.endsWith("/validate")) return json(checked);
    if (pathname.endsWith("/runs")) {
      return request.method === "POST"
        ? json({ job_id: "j1", run_id: "r1" }, 202)
        : json({ items: [], total: 0 });
    }
    if (pathname.endsWith("/runs/r1")) return json(run);
    return json({});
  });
});
afterEach(() => vi.unstubAllGlobals());

function open(projectId: string | null = "j") {
  const store = createBuilderStore({
    id: "p",
    name: "P",
    project_id: projectId,
    ...buildLinearGraph({}),
  });
  const env: BuilderEnv = {
    store,
    rules,
    vocabulary: {} as Vocabulary,
    openGuide: () => {},
  };
  renderWithClient(
    <BuilderContext value={env}>
      <HealthBadge />
      <RunBar />
      <RunFooter />
    </BuilderContext>,
  );
  return store;
}

function ask(question = "What is it?") {
  fireEvent.change(screen.getByLabelText("Question"), {
    target: { value: question },
  });
  fireEvent.click(screen.getByRole("button", { name: "Run" }));
}
const runs = () => posts.filter((path) => path.endsWith("/runs"));

describe("running a pipeline", () => {
  it("follows the run to its answer", async () => {
    const store = open();
    run = record("running", {
      node_states: { "chunker-1": { type: "chunker", status: "running" } },
    });
    ask();
    await waitFor(() =>
      expect(store.getState().runStates["chunker-1"]).toEqual({
        status: "running",
      }),
    );
    expect(runs()).toHaveLength(1);
    await waitFor(() => expect(Stream.all).toHaveLength(1));
    const checks = () =>
      posts.filter((path) => path.endsWith("/validate")).length;
    await act(() => new Promise((done) => setTimeout(done, 2 * CHECK_DELAY)));
    const before = checks();
    run = record("completed", {
      node_states: {
        "chunker-1": {
          type: "chunker",
          status: "completed",
          ms: 4,
          output: { chunks: 7 },
        },
        "embedder-1": {
          type: "embedder",
          status: "completed",
          ms: 4,
          output: { chunks: 7, embedded_now: 2 },
        },
      },
      output: {
        status: "partial",
        total_cost_usd: 0,
        answers: [
          {
            node_id: "generator-1",
            status: "partial",
            text: "It is a test.",
            citations: [],
            model: "stub",
            provider: "fake",
            notes: ["cut short"],
          },
        ],
      },
    });
    act(() => {
      Stream.all[0].emit("progress", {
        status: "running",
        progress: 60,
        message: "Chunker: done (1/7)",
      });
      Stream.all[0].emit("completed", { status: "completed", result: {} });
    });
    expect(await screen.findByText("It is a test.")).toBeInTheDocument();
    expect(screen.getByText("Completed in part")).toBeInTheDocument();
    expect(screen.queryByText("Completed")).not.toBeInTheDocument();
    expect(screen.getByText("cut short")).toBeInTheDocument();
    expect(screen.getByText("Skipped (cached)").nextSibling).toHaveTextContent(
      "5",
    );
    expect(store.getState().runStates["chunker-1"]).toEqual({
      status: "completed",
      ms: 4,
    });
    expect(store.getState().runStates["source-1"]).toEqual({
      status: "not_run",
    });
    expect(store.getState().previews["chunker-1"]).toEqual({ chunks: 7 });
    // The run may have changed the stored chunks, so the graph is checked again.
    await waitFor(() => expect(checks()).toBe(before + 1));
  });

  it("gives the reasons for an invalid graph and starts nothing", async () => {
    checked = report([issue("invalid_config", "needs a document", "source-1")]);
    const store = open();
    ask();
    const reason = await screen.findByRole("button", {
      name: /: needs a document$/,
    });
    expect(runs()).toHaveLength(0);
    fireEvent.click(reason);
    expect(store.getState().selectedId).toBe("source-1");
  });

  it.each([
    [null, "What is it?", "Choose a project first"],
    ["j", "   ", "Type a question"],
  ])("starts nothing for project %s and question %j", (project, text, why) => {
    open(project);
    ask(text);
    expect(screen.getByRole("dialog")).toHaveTextContent(why);
    expect(runs()).toHaveLength(0);
  });

  it("asks before a run that replaces the project's chunks", async () => {
    checked = report(
      [],
      [issue("replaces_project_chunks", "replaces", "chunker-1")],
    );
    open();
    ask();
    expect(
      await screen.findByText("This replaces the project's stored chunks."),
    ).toBeInTheDocument();
    expect(runs()).toHaveLength(0);
    fireEvent.click(
      within(screen.getByRole("alertdialog")).getByRole("button", {
        name: "Run",
      }),
    );
    await waitFor(() => expect(runs()).toHaveLength(1));
  });

  it("checks again when the graph changed while the confirmation was open", async () => {
    checked = report(
      [],
      [issue("replaces_project_chunks", "replaces", "chunker-1")],
    );
    const store = open();
    ask();
    const dialog = await screen.findByRole("alertdialog");
    act(() => store.getState().updateConfig("chunker-1", { chunk_size: 300 }));
    checked = report([issue("invalid_config", "bad size", "chunker-1")]);
    fireEvent.click(within(dialog).getByRole("button", { name: "Run" }));
    expect(await screen.findByText(/: bad size/)).toBeInTheDocument();
    expect(runs()).toHaveLength(0);
  });
});

describe("health", () => {
  it("counts the errors and selects the node of one", async () => {
    checked = report([
      issue("invalid_config", "bad size", "chunker-1"),
      issue("findings_left_out", "4 more findings are not listed", null),
    ]);
    const store = open();
    fireEvent.click(
      await screen.findByRole("button", { name: "Pipeline check: 1+ errors" }),
    );
    expect(
      screen.getByText("4 more findings are not listed"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /: bad size$/ }));
    expect(store.getState().selectedId).toBe("chunker-1");
  });

  it("never shows ready when the check failed", async () => {
    vi.stubGlobal("fetch", async () => json({}, 500));
    open();
    expect(
      await screen.findByRole("button", {
        name: "Pipeline check: Could not check",
      }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Ready")).not.toBeInTheDocument();
  });
});
