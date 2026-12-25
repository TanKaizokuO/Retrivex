// covers: F-UI-36, F-UI-37
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { toGraph } from "@/components/builder/graph-adapter";
import { contentOf, createBuilderStore } from "@/components/builder/store";
import type { BuilderSource } from "@/components/builder/types";
import { buildLinearGraph } from "@/lib/pipeline-graph";
import rules from "@/test/fixtures/pipeline-rules.json";

const source = (over: Partial<BuilderSource> = {}): BuilderSource => ({
  id: "p1",
  name: "First",
  updated_at: "2026-01-01T00:00:00Z",
  ...buildLinearGraph({ chunker: { chunk_size: 400 }, reranker: {} }),
  ...over,
});

const open = (over: Partial<BuilderSource> = {}) =>
  createBuilderStore(source(over));

/** What a save would send, to compare two states. */
function graph(store: ReturnType<typeof createBuilderStore>) {
  const { nodes, edges } = store.getState();
  return toGraph(nodes, edges);
}

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("history", () => {
  it("undoes and redoes add, delete with its edges, connect, disconnect and clear", () => {
    const store = open();
    const state = () => store.getState();
    const seen = [graph(store)];
    const actions = [
      () => state().addNode("reranker", "r2", { x: 10, y: 20 }),
      () => state().removeNode("retriever-1"),
      () => state().connect(rules, "embedder-1", "r2"),
      () => state().disconnect("source-1->chunker-1"),
      () => state().connect(rules, "source-1", "chunker-1"),
      () => state().clear(),
    ];
    for (const action of actions) {
      action();
      seen.push(graph(store));
    }
    // r2 is a reranker, which an embedder cannot feed: refused, so no entry.
    expect(state().past).toHaveLength(5);
    expect(seen[2].edges).not.toContainEqual(
      expect.objectContaining({ source: "retriever-1" }),
    );
    const entries = [seen[0], seen[1], seen[2], seen[4], seen[5], seen[6]];
    for (let at = entries.length - 2; at >= 0; at--) {
      state().undo();
      expect(graph(store)).toEqual(entries[at]);
    }
    expect(state().dirty).toBe(false);
    for (let at = 1; at < entries.length; at++) {
      state().redo();
      expect(graph(store)).toEqual(entries[at]);
    }
    expect(state().dirty).toBe(true);
  });

  it("records a drag as one entry, and a drag that goes nowhere as none", () => {
    const store = open();
    const state = () => store.getState();
    const move = (x: number) =>
      state().applyNodes(
        state().nodes.map((n) =>
          n.id === "chunker-1" ? { ...n, position: { x, y: 0 } } : n,
        ),
      );
    state().beginMove();
    move(300);
    vi.advanceTimersByTime(2000);
    move(400);
    state().moveEnd();
    expect(state().past).toHaveLength(1);
    state().undo();
    expect(state().nodes[1].position).toEqual({ x: 260, y: 0 });
    expect(state().dirty).toBe(false);

    state().beginMove();
    move(500);
    move(260);
    state().moveEnd();
    expect(state().past).toHaveLength(0);
  });

  it("records moves by keyboard, joining quick ones", () => {
    const store = open();
    const state = () => store.getState();
    for (const x of [265, 270, 275]) {
      state().applyNodes(
        state().nodes.map((n) =>
          n.id === "chunker-1" ? { ...n, position: { x, y: 0 } } : n,
        ),
      );
      vi.advanceTimersByTime(100);
    }
    expect(state().past).toHaveLength(1);
    state().undo();
    expect(state().nodes[1].position.x).toBe(260);
  });

  it("joins quick config edits of one node, not of two nodes or after a pause", () => {
    const store = open();
    const state = () => store.getState();
    state().updateConfig("chunker-1", { chunk_size: 600 });
    vi.advanceTimersByTime(400);
    state().updateConfig("chunker-1", { chunk_size: 700 });
    expect(state().past).toHaveLength(1);
    state().updateConfig("reranker-1", { top_n: 7 });
    expect(state().past).toHaveLength(2);
    vi.advanceTimersByTime(600);
    state().updateConfig("reranker-1", { top_n: 8 });
    expect(state().past).toHaveLength(3);
    // The same value again is not an edit.
    state().updateConfig("reranker-1", { top_n: 8 });
    expect(state().past).toHaveLength(3);
    state().undo();
    state().undo();
    state().undo();
    expect(state().nodes[1].data.config).toEqual({ chunk_size: 400 });
  });

  it("keeps 50 entries and forgets the future on a new edit", () => {
    const store = open();
    const state = () => store.getState();
    for (let i = 1; i <= 51; i++) {
      state().updateConfig("chunker-1", { chunk_size: 400 + i });
      vi.advanceTimersByTime(600);
    }
    expect(state().past).toHaveLength(50);
    expect(state().past[0].nodes[1].data.config).toEqual({ chunk_size: 401 });
    state().undo();
    expect(state().future).toHaveLength(1);
    state().updateConfig("chunker-1", { overlap: 1 });
    expect(state().future).toHaveLength(0);
  });

  it("leaves selection, measurements and run states out of it", () => {
    const store = open();
    const state = () => store.getState();
    state().select("chunker-1");
    state().applyNodes(
      state().nodes.map((n) => ({ ...n, measured: { width: 1, height: 1 } })),
    );
    state().setRunState("chunker-1", { status: "completed" });
    expect(state().past).toHaveLength(0);
    expect(state().dirty).toBe(false);
    state().updateConfig("chunker-1", { overlap: 3 });
    state().select("reranker-1");
    state().undo();
    expect(state().selectedId).toBe("reranker-1");
    expect(state().nodes.filter((n) => n.selected).map((n) => n.id)).toEqual([
      "reranker-1",
    ]);
    expect(state().nodes[1].measured).toEqual({ width: 1, height: 1 });
    expect(state().runStates["chunker-1"]).toEqual({ status: "completed" });
  });
});

describe("replacing and merging", () => {
  const recommended = {
    ...buildLinearGraph({
      chunker: { primary: "semantic" },
      retriever: { primary: "mmr" },
      reranker: { primary: "flashrank" },
    }),
    settings: { origin: { kind: "recommendation" as const } },
  };

  it("replaces the graph in one entry, keeping the query volume", () => {
    const store = open({ settings: { queries_per_month: 7 } });
    const before = graph(store);
    store.getState().replaceGraph(recommended);
    expect(store.getState().settings).toEqual({
      queries_per_month: 7,
      origin: { kind: "recommendation" },
    });
    expect(store.getState().past).toHaveLength(1);
    store.getState().undo();
    expect(graph(store)).toEqual(before);
    expect(store.getState().settings).toEqual({ queries_per_month: 7 });
    expect(store.getState().dirty).toBe(false);
  });

  it("merges settings onto the node of the same type and adds no second one", () => {
    const store = open({
      ...buildLinearGraph({
        chunker: { chunk_size: 400, mine: "kept" } as object,
        reranker: {
          primary: "bm25",
          model: "old",
          techniques: [
            { id: "bm25", enabled: true, confidence: 0.5, reasoning: "why" },
          ],
        },
      }),
    });
    store.getState().removeNode("generator-1");
    store.getState().mergeGraph(recommended, rules);
    const { nodes, edges } = store.getState();
    expect(nodes.map((n) => n.type).sort()).toEqual(
      recommended.nodes.map((n) => n.type).sort(),
    );
    expect(nodes.find((n) => n.type === "chunker")?.data.config).toEqual({
      chunk_size: 400,
      mine: "kept",
      primary: "semantic",
    });
    expect(nodes.find((n) => n.type === "reranker")?.data.config).toEqual({
      primary: "flashrank",
      model: null,
      techniques: [
        { id: "bm25", enabled: true, confidence: 0.5, reasoning: "why" },
        { id: "flashrank", enabled: true, confidence: 0, reasoning: "" },
      ],
    });
    expect(edges).toContainEqual(
      expect.objectContaining({ target: "generator-1" }),
    );
    store.getState().undo();
    expect(store.getState().nodes).toHaveLength(nodes.length - 1);
  });
});

describe("saved state", () => {
  it("compares with what was saved, not with a flag", () => {
    const store = open();
    const state = () => store.getState();
    state().setName("Second");
    expect(state().dirty).toBe(true);
    state().setName("First");
    expect(state().dirty).toBe(false);
    state().setName("  ");
    expect(state().name).toBe("Untitled Pipeline");
    state().setSettings({ queries_per_month: 9 });
    expect(state().past).toHaveLength(0);
  });

  it("stays dirty for edits made while a save was under way", () => {
    const store = open();
    const state = () => store.getState();
    state().updateConfig("chunker-1", { overlap: 1 });
    const sent = { ...graph(store), name: state().name };
    vi.advanceTimersByTime(600);
    state().updateConfig("chunker-1", { overlap: 2 });
    state().markSaved(sent, {
      ...source(),
      ...sent,
      updated_at: "2026-01-02T00:00:00Z",
    });
    expect(state().dirty).toBe(true);
    state().undo();
    expect(state().dirty).toBe(false);
  });

  it("takes a newer server copy only when nothing here would be lost", () => {
    const store = open();
    const state = () => store.getState();
    const newer = source({ name: "Elsewhere", updated_at: "2026-02-01Z" });
    state().syncServer(newer);
    expect(state().name).toBe("Elsewhere");
    state().updateConfig("chunker-1", { overlap: 1 });
    state().syncServer(
      source({ name: "Again", updated_at: "2026-03-01T00:00:00Z" }),
    );
    expect(state().name).toBe("Elsewhere");
    expect(state().stale).toBe(true);
    expect(state().nodes[1].data.config).toEqual({
      chunk_size: 400,
      overlap: 1,
    });
  });

  it("takes the server's copy once the edits that held it back are undone", () => {
    const store = open();
    const state = () => store.getState();
    // Held back by a rename: taking back an edit by undo leaves a step to redo.
    state().setName("Mine");
    state().syncServer(
      source({ name: "Elsewhere", updated_at: "2026-02-01T00:00:00Z" }),
    );
    expect(state()).toMatchObject({ name: "Mine", stale: true });
    state().setName("First");
    expect(state()).toMatchObject({
      name: "Elsewhere",
      stale: false,
      dirty: false,
      tookOver: true,
      past: [],
      future: [],
    });
    state().setName("Mine");
    expect(state().tookOver).toBe(false);
  });

  it("is not stale when the change elsewhere is taken back", () => {
    const store = open();
    store.getState().updateConfig("chunker-1", { overlap: 1 });
    store
      .getState()
      .syncServer(source({ name: "B", updated_at: "2026-02-01T00:00:00Z" }));
    store
      .getState()
      .syncServer(source({ updated_at: "2026-03-01T00:00:00Z" }));
    expect(store.getState()).toMatchObject({ stale: false, dirty: true });
    store.getState().undo();
    expect(store.getState().name).toBe("First");
  });

  it("is not disturbed by a change that is not the graph's", () => {
    const store = open();
    store.getState().updateConfig("chunker-1", { overlap: 1 });
    store.getState().syncServer(source({ updated_at: "2026-03-01T00:00:00Z" }));
    expect(store.getState().stale).toBe(false);
    expect(store.getState().past).toHaveLength(1);
  });
});

describe("versions saved elsewhere (review F3a)", () => {
  const later = "2026-02-01T00:00:00Z";
  const latest = "2026-03-01T00:00:00Z";
  /** The server's copy of what `store` would send, with the defaults it fills in. */
  const filled = (
    store: ReturnType<typeof createBuilderStore>,
    over: Partial<BuilderSource> = {},
    extra: object = {},
  ) => {
    const { nodes, edges } = graph(store);
    return source({
      version: 4,
      updated_at: later,
      settings: { queries_per_month: 1000, origin: null },
      nodes: nodes.map((node) =>
        node.type === "chunker"
          ? {
              ...node,
              label: null,
              config: {
                primary: "recursive",
                techniques: [],
                ...node.config,
                ...extra,
              },
            }
          : node,
      ),
      edges,
      ...over,
    });
  };
  const defaults = (type: string, key: string) =>
    type === "chunker" && key === "primary" ? "recursive" : undefined;
  const openAt = () =>
    createBuilderStore(source({ version: 3 }), { defaults });

  it("keeps the undone edit when an undo leaves nothing unsaved", () => {
    const store = openAt();
    const state = () => store.getState();
    state().updateConfig("chunker-1", { chunk_size: 300 });
    state().syncServer(
      source({ name: "Elsewhere", version: 4, updated_at: later }),
    );
    state().undo();
    expect(state()).toMatchObject({
      name: "First",
      stale: true,
      dirty: false,
      otherVersion: 4,
    });
    state().redo();
    expect(state().nodes[1].data.config).toMatchObject({ chunk_size: 300 });
    expect(state()).toMatchObject({ stale: true, dirty: true });
  });

  it.each([
    ["what was last sent", true],
    ["what is shown", false],
  ])("counts a copy equal to %s as saved", (_, sent) => {
    const store = openAt();
    const state = () => store.getState();
    state().updateConfig("chunker-1", { overlap: 1 });
    if (sent) state().noteSent(contentOf(state()));
    state().syncServer(filled(store));
    expect(state()).toMatchObject({
      dirty: false,
      stale: false,
      version: 4,
    });
    expect(state().past).toHaveLength(1);
  });

  it("keeps later edits unsaved when the lost save arrives", () => {
    const store = openAt();
    const state = () => store.getState();
    state().updateConfig("chunker-1", { overlap: 1 });
    state().noteSent(contentOf(state()));
    const copy = filled(store);
    vi.advanceTimersByTime(600);
    state().updateConfig("chunker-1", { overlap: 2 });
    state().syncServer(copy);
    expect(state()).toMatchObject({ dirty: true, stale: false, version: 4 });
    state().undo();
    expect(state().dirty).toBe(false);
  });

  it("does not count a copy with another value in a field not sent", () => {
    const store = openAt();
    store.getState().updateConfig("chunker-1", { overlap: 1 });
    store.getState().noteSent(contentOf(store.getState()));
    store.getState().syncServer(filled(store, {}, { primary: "sentence" }));
    expect(store.getState()).toMatchObject({ stale: true, dirty: true });
  });

  it("ignores an answer older than the last save", () => {
    const store = openAt();
    const state = () => store.getState();
    state().updateConfig("chunker-1", { overlap: 1 });
    state().markSaved(
      contentOf(state()),
      filled(store, { updated_at: latest }),
    );
    // A project change answered after the save that followed it.
    state().syncServer(
      source({ version: 3, updated_at: later, project_id: "old" }),
    );
    expect(state()).toMatchObject({
      dirty: false,
      stale: false,
      version: 4,
      projectId: null,
    });
    expect(state().past).toHaveLength(1);
  });

  it("follows the version when the graph comes back as it was", () => {
    const store = openAt();
    store.getState().syncServer(source({ version: 5, updated_at: later }));
    expect(store.getState()).toMatchObject({ version: 5, stale: false });
  });

  it("keeps a newer copy that arrived before the save was answered", () => {
    const store = openAt();
    const state = () => store.getState();
    state().updateConfig("chunker-1", { overlap: 1 });
    const sent = contentOf(state());
    const answer = filled(store);
    state().noteSent(sent);
    vi.advanceTimersByTime(600);
    state().updateConfig("chunker-1", { overlap: 2 });
    state().syncServer(
      source({ name: "Theirs", version: 5, updated_at: latest }),
    );
    state().markSaved(sent, answer);
    expect(state()).toMatchObject({
      stale: true,
      version: 4,
      otherVersion: 5,
    });
  });
});

describe("stores", () => {
  it("share nothing", () => {
    const first = open();
    const second = open({ id: "p2" });
    first.getState().addNode("reranker", "r2", { x: 0, y: 0 });
    first.getState().setRunState("r2", { status: "running" });
    expect(second.getState().nodes).toHaveLength(7);
    expect(second.getState().past).toHaveLength(0);
    expect(second.getState().selectedId).toBeNull();
    expect(second.getState().runStates).toEqual({});
  });
});
