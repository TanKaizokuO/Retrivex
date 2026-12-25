// covers: F-UI-33, F-UI-34, F-UI-36, F-UI-56
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Builder } from "@/components/builder/builder";
import { ConfigPanel } from "@/components/builder/config/panel";
import { BuilderContext, type BuilderEnv } from "@/components/builder/context";
import { ExportDialog } from "@/components/builder/export-dialog";
import { HealthBadge } from "@/components/builder/health-badge";
import { RunBar } from "@/components/builder/run-bar";
import { RunFooter } from "@/components/builder/run-footer";
import { SaveButton } from "@/components/builder/save-button";
import { createBuilderStore } from "@/components/builder/store";
import type { BuilderSource } from "@/components/builder/types";
import type { Vocabulary } from "@/lib/api/types";
import { buildLinearGraph } from "@/lib/pipeline-graph";
import { failure, json } from "@/test/fixtures/auth";
import rules from "@/test/fixtures/pipeline-rules.json";
import { renderWithClient } from "@/test/render";

const vocabulary = {
  stages: { chunking: [], retrieval: [], reranking: [] },
  node_types: [],
  defaults: { embedding_model: "hash-384" },
  llm: { configured: false, default_model: null, models: [] },
} as unknown as Vocabulary;

const issue = (code: string, message: string) => ({
  code,
  message,
  node_id: null,
  edge: null,
  field: null,
});

const record = (over: object = {}) => ({
  id: "r1",
  pipeline_id: "p",
  job_id: "j1",
  status: "completed",
  query: "What is it?",
  error: null,
  version: 3,
  total_cost_usd: 0,
  node_states: Object.fromEntries(
    buildLinearGraph({ reranker: {} }).nodes.map((node) => [
      node.id,
      { type: node.type, status: "completed", ms: 12, output: null },
    ]),
  ),
  output: null,
  ...over,
});

/** A server that keeps one pipeline and refuses a version that is not its own. */
function makeServer() {
  let minute = 0;
  const at = () => `2026-01-01T00:${String(++minute).padStart(2, "0")}:00Z`;
  return {
    pipeline: {
      id: "p",
      name: "P",
      project_id: "j",
      version: 3,
      updated_at: at(),
      ...buildLinearGraph({ reranker: {} }),
    } as BuilderSource & { version: number },
    patches: [] as Record<string, unknown>[],
    runs: [] as Record<string, unknown>[],
    warnings: [] as object[],
    checks: 0,
    documents: [] as { id: string; status: string }[],
    record: record(),
    /** Answers to PATCH wait for this. */
    held: null as Promise<void> | null,
    /** A PATCH is answered with this failure instead. */
    broken: null as string | null,
    /** Another window saves. */
    elsewhere(change: Partial<BuilderSource> = { name: "Theirs" }) {
      this.pipeline = {
        ...this.pipeline,
        ...change,
        version: this.pipeline.version + 1,
        updated_at: at(),
      };
    },
    stamp: at,
  };
}
let server = makeServer();

const changed = () =>
  json(
    {
      error: {
        code: "ALREADY_EXISTS",
        message: "This pipeline was changed elsewhere",
        details: {
          reason: "version_changed",
          current_version: server.pipeline.version,
        },
      },
    },
    409,
  );
const stale = (body: { expected_version?: number }) =>
  body.expected_version !== undefined &&
  body.expected_version !== server.pipeline.version;

beforeEach(() => {
  server = makeServer();
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  vi.stubGlobal(
    "EventSource",
    class {
      addEventListener() {}
      close() {}
    },
  );
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    const method = request.method;
    if (pathname === "/api/v1/projects/j/documents") {
      return json({
        items: server.documents.map((document) => ({
          ...document,
          original_filename: "new.txt",
          is_processed: document.status === "ready",
        })),
        total: server.documents.length,
      });
    }
    if (pathname.endsWith("/validate")) {
      server.checks += 1;
      return json({
        errors: [],
        warnings: server.warnings,
        valid: true,
        health: server.warnings.length ? "yellow" : "green",
        estimated_cost: null,
      });
    }
    if (pathname === "/api/v1/pipelines/p") {
      if (method !== "PATCH") return json(server.pipeline);
      const body = await request.json();
      server.patches.push(body);
      await server.held;
      if (server.broken) return failure(500, "INTERNAL_ERROR", server.broken);
      if (stale(body)) return changed();
      const sent = { ...body };
      delete sent.expected_version;
      server.pipeline = {
        ...server.pipeline,
        ...sent,
        version: server.pipeline.version + ("nodes" in sent ? 1 : 0),
        updated_at: server.stamp(),
      };
      return json(server.pipeline);
    }
    if (pathname.endsWith("/runs")) {
      if (method !== "POST") return json({ items: [], total: 0 });
      const body = await request.json();
      server.runs.push(body);
      if (stale(body)) return changed();
      return json({ job_id: "j1", run_id: "r1" }, 202);
    }
    if (pathname.endsWith("/runs/r1")) return json(server.record);
    if (pathname.endsWith("/export")) {
      return json(
        {
          error: {
            code: "VALIDATION_ERROR",
            message: "This pipeline cannot be exported",
            details: { reason: "export_unsupported", node_id: "chunker-1" },
          },
        },
        422,
      );
    }
    return json({ items: [], total: 0 });
  });
});
afterEach(() => vi.unstubAllGlobals());

/** The toolbar's saving and running parts over a store the test can reach. */
function parts() {
  const store = createBuilderStore(server.pipeline);
  const env: BuilderEnv = { store, rules, vocabulary, openGuide: () => {} };
  renderWithClient(
    <BuilderContext value={env}>
      <HealthBadge />
      <RunBar />
      <RunFooter />
      <SaveButton />
      <ExportDialog />
    </BuilderContext>,
  );
  return store;
}

async function builder() {
  const user = userEvent.setup();
  const shown = renderWithClient(
    <Builder pipeline={server.pipeline} rules={rules} vocabulary={vocabulary} />,
  );
  await waitFor(() =>
    expect(document.querySelector(".react-flow__node")).not.toBeNull(),
  );
  return { user, ...shown };
}

const edit = (store: ReturnType<typeof parts>, size = 300) =>
  act(() => store.getState().updateConfig("chunker-1", { chunk_size: size }));
const press = (name: string | RegExp) =>
  fireEvent.click(screen.getByRole("button", { name }));
function run() {
  fireEvent.change(screen.getByLabelText("Question"), {
    target: { value: "What is it?" },
  });
  press("Run");
}
const nodeElement = (id: string) =>
  document.querySelector<HTMLElement>(`.react-flow__node[data-id="${id}"]`)!;
/** React Flow hides a node until it is measured, which jsdom never does. */
const bin = (id: string, name: string) =>
  within(nodeElement(id)).getByLabelText(`Delete ${name}`);
const chunkSize = (store: ReturnType<typeof parts>) =>
  store.getState().nodes.find((n) => n.id === "chunker-1")?.data.config
    ?.chunk_size;

describe("a version saved elsewhere (1, 7)", () => {
  it("is not replaced by a run confirmed after it arrived", async () => {
    server.warnings = [issue("replaces_project_chunks", "replaces chunks")];
    const store = parts();
    edit(store);
    run();
    const dialog = await screen.findByRole("alertdialog");
    act(() => {
      server.elsewhere();
      store.getState().syncServer(server.pipeline);
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Run" }));
    expect(await screen.findByText(/changed elsewhere, so nothing/)).toBeTruthy();
    expect(server.patches).toHaveLength(0);
    expect(server.runs).toHaveLength(0);
  });

  it("is not run unasked from a copy without edits", async () => {
    const store = parts();
    server.elsewhere();
    run();
    expect(await screen.findByText(/changed elsewhere, so nothing/)).toBeTruthy();
    expect(server.runs).toMatchObject([{ expected_version: 3 }]);
    expect(store.getState()).toMatchObject({
      runId: null,
      name: "Theirs",
      version: 4,
      tookOver: true,
    });
  });

  it("is not replaced by the save a run makes, and the edits are kept", async () => {
    const store = parts();
    edit(store);
    server.elsewhere();
    run();
    expect(await screen.findByText(/changed elsewhere, so nothing/)).toBeTruthy();
    expect(server.patches).toMatchObject([{ expected_version: 3 }]);
    expect(server.runs).toHaveLength(0);
    expect(server.pipeline.name).toBe("Theirs");
    expect(store.getState()).toMatchObject({ stale: true, dirty: true });
    expect(chunkSize(store)).toBe(300);
  });

  it("is replaced only on the user's word, naming the version they saw", async () => {
    const store = parts();
    edit(store);
    server.elsewhere();
    press("Save");
    await waitFor(() => expect(store.getState().stale).toBe(true));
    press("Save");
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("version 4");
    // A third window saves while the question is open: that one was not shown.
    act(() => {
      server.elsewhere({ name: "Third" });
      store.getState().syncServer(server.pipeline);
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Replace it" }));
    await waitFor(() => expect(server.patches).toHaveLength(2));
    expect(server.patches[1]).toMatchObject({ expected_version: 4 });
    expect(server.pipeline.name).toBe("Third");

    press("Save");
    press("Replace it");
    await waitFor(() => expect(store.getState().dirty).toBe(false));
    expect(server.patches[2]).toMatchObject({ expected_version: 5 });
    expect(store.getState()).toMatchObject({ stale: false, version: 6 });
  });

  it("is not claimed for two saves in a row, nor for a run behind a save", async () => {
    const store = parts();
    edit(store);
    let release = () => {};
    server.held = new Promise<void>((done) => (release = done));
    press("Save");
    await waitFor(() => expect(server.patches).toHaveLength(1));
    edit(store, 301);
    run();
    await new Promise((done) => setTimeout(done, 50));
    // One save at a time: the second one waits to know the new version.
    expect(server.patches).toHaveLength(1);
    server.held = null;
    release();
    await waitFor(() => expect(server.runs).toHaveLength(1));
    expect(server.patches).toMatchObject([
      { expected_version: 3 },
      { expected_version: 4 },
    ]);
    expect(server.runs[0]).toMatchObject({ expected_version: 5 });
    expect(store.getState()).toMatchObject({ stale: false, dirty: false });
  });
});

describe("results of another version (3)", () => {
  it("names both versions in the footer and says so on the nodes", async () => {
    await builder();
    run();
    await waitFor(() =>
      expect(nodeElement("chunker-1")).toHaveTextContent("Completed in 12 ms"),
    );
    fireEvent.click(
      bin("reranker-1", "Reranker"),
    );
    expect(nodeElement("chunker-1")).toHaveTextContent(
      "Completed in 12 ms (before your changes)",
    );
    press("Save");
    await waitFor(() =>
      expect(nodeElement("chunker-1")).toHaveTextContent(
        "Completed in 12 ms (version 3)",
      ),
    );
    expect(screen.getByRole("region", { name: "Run" })).toHaveTextContent(
      "Results are from version 3; the pipeline is now version 4.",
    );
  });

  it("does not put an ended run on the nodes of a replaced graph", async () => {
    const store = parts();
    run();
    await waitFor(() =>
      expect(store.getState().runStates["chunker-1"]).toMatchObject({
        status: "completed",
      }),
    );
    act(() => store.getState().replaceGraph(buildLinearGraph({ reranker: null })));
    await new Promise((done) => setTimeout(done, 20));
    expect(store.getState().runStates).toEqual({});
  });

  it("keeps a run of the same graph on the nodes when that version is loaded", async () => {
    server.record = record({ status: "running", version: 3 });
    const store = parts();
    run();
    await waitFor(() =>
      expect(store.getState().runStates["chunker-1"]).toBeDefined(),
    );
    // Another window renames: the graph and its version stay.
    act(() => {
      server.pipeline = {
        ...server.pipeline,
        name: "Renamed",
        updated_at: server.stamp(),
      };
      store.getState().syncServer(server.pipeline);
    });
    expect(store.getState().name).toBe("Renamed");
    await waitFor(() =>
      expect(store.getState().runStates["chunker-1"]).toBeDefined(),
    );
  });
});

describe("two embedders (6)", () => {
  const embedder = (chunks: number, embedded_now: number) => ({
    type: "embedder",
    status: "completed",
    ms: 1,
    output: { chunks, embedded_now },
  });
  const figures = async (node_states: object) => {
    server.record = record({ node_states });
    parts();
    run();
    const footer = await screen.findByRole("region", { name: "Run" });
    await within(footer).findByText("Embedded");
    return (label: string) =>
      within(footer).getByText(label).nextElementSibling?.textContent;
  };

  it("are added up", async () => {
    const figure = await figures({
      "embedder-1": embedder(100, 40),
      "embedder-2": embedder(100, 40),
    });
    expect([figure("Embedded"), figure("Skipped (cached)")]).toEqual([
      "80",
      "120",
    ]);
  });

  it("give no figure when one of them has none", async () => {
    const figure = await figures({
      "embedder-1": { type: "embedder", status: "failed", output: null },
      "embedder-2": embedder(100, 40),
    });
    expect([figure("Embedded"), figure("Skipped (cached)")]).toEqual([
      "Not available",
      "Not available",
    ]);
  });
});

describe("one save state (9)", () => {
  it("forgets a failed save once a run has saved", async () => {
    const store = parts();
    edit(store);
    server.broken = "database is down";
    press("Save");
    expect(await screen.findByText(/Not saved\. database is down/)).toBeTruthy();
    server.broken = null;
    run();
    await waitFor(() => expect(server.runs).toHaveLength(1));
    edit(store, 301);
    expect(screen.queryByText(/database is down/)).toBeNull();
  });

  it("forgets it when the other version is loaded", async () => {
    const store = parts();
    edit(store);
    server.broken = "database is down";
    press("Save");
    expect(await screen.findByText(/Not saved\. database is down/)).toBeTruthy();
    act(() => {
      server.elsewhere();
      store.getState().syncServer(server.pipeline);
      store.getState().takeServer();
    });
    edit(store, 302);
    expect(screen.queryByText(/database is down/)).toBeNull();
  });

  it("is shared with the export dialog", async () => {
    const store = parts();
    edit(store);
    server.broken = "database is down";
    press("Save");
    expect(await screen.findByText(/Not saved\. database is down/)).toBeTruthy();
    press("Export code");
    expect(within(screen.getByRole("dialog")).getByRole("alert")).toHaveTextContent(
      "database is down",
    );
  });
});

describe("the banner (2)", () => {
  it("offers the other version and takes it from there", async () => {
    const { rerender } = await builder();
    fireEvent.click(
      bin("reranker-1", "Reranker"),
    );
    server.elsewhere();
    rerender(
      <Builder pipeline={server.pipeline} rules={rules} vocabulary={vocabulary} />,
    );
    press("Undo");
    // Nothing is unsaved, but the undone step would be lost: the banner stays.
    expect(screen.getByText(/changed elsewhere/)).toBeTruthy();
    press("Load the other version");
    expect(screen.getByText("The version saved elsewhere was loaded.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Theirs" })).toBeTruthy();
    expect(document.activeElement).toBe(
      screen.getByRole("region", { name: "Canvas" }),
    );
  });
});

describe("keyboard (10)", () => {
  it("keeps the focus on the canvas after the bin button", async () => {
    const { user } = await builder();
    bin("chunker-1", "Chunker").focus();
    await user.keyboard("{Enter}");
    expect(document.querySelectorAll(".react-flow__node")).toHaveLength(6);
    expect(document.activeElement).toBe(
      screen.getByRole("region", { name: "Canvas" }),
    );
  });

  it("does not remove a node for Delete on a control inside it", async () => {
    const { user } = await builder();
    bin("chunker-1", "Chunker")
      .focus();
    await user.keyboard("{Delete}{Backspace}");
    expect(document.querySelectorAll(".react-flow__node")).toHaveLength(7);
    nodeElement("chunker-1").focus();
    await user.keyboard("{Delete}");
    expect(document.querySelectorAll(".react-flow__node")).toHaveLength(6);
  });

  it("leaves Undo and Redo focusable when there is nothing to do", async () => {
    const { user } = await builder();
    fireEvent.click(
      bin("chunker-1", "Chunker"),
    );
    const undo = screen.getByRole("button", { name: "Undo" });
    undo.focus();
    await user.keyboard("{Enter}");
    expect(document.activeElement).toBe(undo);
    expect(undo).not.toBeDisabled();
    expect(undo).toHaveAttribute("aria-disabled", "true");
  });
});

describe("the export dialog", () => {
  it("gives the focus to the node it shows", async () => {
    await builder();
    const trigger = screen.getByRole("button", { name: "Export code" });
    trigger.focus();
    fireEvent.click(trigger);
    fireEvent.click(await screen.findByRole("button", { name: "Show the node" }));
    await waitFor(() =>
      expect(document.activeElement).toBe(nodeElement("chunker-1")),
    );
  });
});

describe("documents added on the Source node (4)", () => {
  const sent: FakeXhr[] = [];
  class FakeXhr {
    upload = {};
    status = 201;
    responseText = JSON.stringify({ id: "d1" });
    onload?: () => void;
    open() {}
    setRequestHeader() {}
    getResponseHeader() {
      return null;
    }
    abort() {}
    send() {
      sent.push(this);
    }
  }

  function source(mode: "project" | "documents") {
    const store = createBuilderStore(server.pipeline);
    store.getState().updateConfig("source-1", { mode, document_ids: [] });
    const env: BuilderEnv = { store, rules, vocabulary, openGuide: () => {} };
    renderWithClient(
      <BuilderContext value={env}>
        <HealthBadge />
        <ConfigPanel
          nodeId="source-1"
          type="source"
          config={{ mode, document_ids: [] }}
          onChange={() => {}}
          vocabulary={vocabulary}
        />
      </BuilderContext>,
    );
  }

  async function upload() {
    await waitFor(() => expect(server.checks).toBe(1));
    fireEvent.change(screen.getByLabelText("Text"), {
      target: { value: "words" },
    });
    press("Add as a text file");
    await waitFor(() => expect(sent).toHaveLength(1));
    server.documents = [{ id: "d1", status: "pending" }];
    act(() => sent[0].onload!());
  }

  beforeEach(() => {
    sent.length = 0;
    vi.stubGlobal("XMLHttpRequest", FakeXhr);
  });

  it.each(["project", "documents"] as const)(
    "are checked when stored and again when ready (%s)",
    async (mode) => {
      source(mode);
      await upload();
      await waitFor(() => expect(server.checks).toBe(2));
      server.documents = [{ id: "d1", status: "ready" }];
      await waitFor(() => expect(server.checks).toBe(3), { timeout: 4000 });
    },
    10_000,
  );

  it("are listed as pending only until they are ready", async () => {
    server.documents = [{ id: "d1", status: "pending" }];
    source("documents");
    expect(await screen.findByText("(pending)")).toBeTruthy();
    server.documents = [{ id: "d1", status: "ready" }];
    await waitFor(() => expect(screen.queryByText("(pending)")).toBeNull(), {
      timeout: 4000,
    });
  }, 10_000);
});

describe("without a language model (12)", () => {
  it("does not name a model on the generator", async () => {
    await builder();
    expect(nodeElement("generator-1")).toHaveTextContent(
      "Offline stub model, temp=",
    );
  });

  it("calls the stub that wrote an answer by the same name", async () => {
    server.record = record({
      output: {
        status: "completed",
        notes: [],
        answers: [
          {
            node_id: "generator-1",
            status: "ok",
            text: "An answer",
            provider: "fake",
            citations: [],
            notes: [],
          },
        ],
      },
    });
    parts();
    run();
    const answer = await screen.findByRole("region", { name: "Answer" });
    expect(within(answer).getByText("Offline stub model")).toBeTruthy();
  });
});

describe("review F3b: what a save says", () => {
  it("leaves a rename made elsewhere alone and takes it over", async () => {
    const store = parts();
    edit(store);
    server.pipeline = { ...server.pipeline, name: "Renamed elsewhere" };
    press("Save");
    await waitFor(() => expect(store.getState().dirty).toBe(false));
    expect(server.patches[0]).not.toHaveProperty("name");
    expect(server.pipeline.name).toBe("Renamed elsewhere");
    expect(store.getState().name).toBe("Renamed elsewhere");
  });

  it("sends a name that was changed here", async () => {
    const store = parts();
    act(() => store.getState().setName("Mine"));
    press("Save");
    await waitFor(() => expect(store.getState().dirty).toBe(false));
    expect(server.patches[0]).toHaveProperty("name", "Mine");
  });

  it("closes the Not saved toast once a save succeeds", async () => {
    const shown = vi.spyOn(toast, "error");
    const closed = vi.spyOn(toast, "dismiss");
    const store = parts();
    edit(store);
    server.broken = "database is down";
    press("Save");
    expect(await screen.findByText(/Not saved\. database is down/)).toBeTruthy();
    expect(shown).toHaveBeenCalledWith("Not saved. database is down", {
      id: "not-saved-p",
    });
    server.broken = null;
    press("Save");
    await waitFor(() => expect(store.getState().dirty).toBe(false));
    expect(closed).toHaveBeenCalledWith("not-saved-p");
  });
});
