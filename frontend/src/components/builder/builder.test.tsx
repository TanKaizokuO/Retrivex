// covers: F-UI-33, F-UI-36, F-UI-37, F-UI-38, F-UI-39, F-UI-40, F-UI-41, F-UI-42
import { createEvent, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Builder } from "@/components/builder/builder";
import type { BuilderSource } from "@/components/builder/types";
import type { Vocabulary } from "@/lib/api/types";
import { buildLinearGraph } from "@/lib/pipeline-graph";
import { json } from "@/test/fixtures/auth";
import rules from "@/test/fixtures/pipeline-rules.json";
import { renderWithClient } from "@/test/render";

const technique = (id: string, over: Record<string, unknown> = {}) => ({
  id,
  label: id.toUpperCase(),
  origin: "registry",
  available: true,
  reason: null,
  ...over,
});

const vocabulary = {
  stages: {
    chunking: [technique("recursive"), technique("sentence")],
    retrieval: [
      technique("hybrid"),
      technique("mmr"),
      technique("adaptive", { available: false, reason: "Deferred" }),
    ],
    reranking: [technique("bm25")],
  },
  node_types: [
    {
      type: "chunker",
      config_schema: {
        properties: {
          primary: { default: "recursive" },
          chunk_size: { default: 512 },
          overlap: { default: 50 },
        },
      },
    },
    {
      type: "retriever",
      config_schema: { properties: { primary: { default: "hybrid" } } },
    },
  ],
  defaults: { embedding_model: "hash-384" },
  llm: { default_model: null },
} as unknown as Vocabulary;

const asked: string[] = [];

beforeEach(() => {
  asked.length = 0;
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  vi.stubGlobal("fetch", async (input: Request) => {
    asked.push(new URL(input.url).pathname + new URL(input.url).search);
    return json({ error: { code: "not_found", message: "no" } }, 404);
  });
});

afterEach(() => vi.unstubAllGlobals());

const graph: BuilderSource = {
  id: "p1",
  name: "First",
  ...buildLinearGraph({ reranker: {} }),
};

async function open(pipeline: BuilderSource = graph) {
  const user = userEvent.setup();
  renderWithClient(
    <Builder pipeline={pipeline} rules={rules} vocabulary={vocabulary} />,
  );
  await screen.findByRole("region", { name: "Canvas" });
  await waitFor(() =>
    expect(document.querySelector(".react-flow__renderer")).not.toBeNull(),
  );
  return user;
}

const palette = () =>
  within(screen.getByRole("complementary", { name: "Node palette" }));
const panel = () =>
  within(screen.getByRole("complementary", { name: "Selected node" }));
const nodes = () => document.querySelectorAll(".react-flow__node");
const node = (id: string) =>
  within(
    document.querySelector(
      `.react-flow__node[data-id="${id}"]`,
    ) as HTMLElement,
  );
const press = (name: RegExp | string) =>
  palette().getByRole("button", { name });

describe("builder", () => {
  it("shows each node with its summary and status in words", async () => {
    await open();
    expect(node("chunker-1").getByText("512 chars, 50 overlap")).toBeTruthy();
    expect(node("source-1").getByText("No document")).toBeTruthy();
    expect(node("retriever-1").getByText("top_k=auto")).toBeTruthy();
    expect(node("embedder-1").getByText("hash-384")).toBeTruthy();
    expect(node("chunker-1").getByText("Not run")).toBeTruthy();
    expect(screen.getByText(/Saving is not available yet/)).toBeTruthy();
  });

  it("adds a node with Enter on the palette, and undoes it from the keyboard", async () => {
    const user = await open();
    const before = nodes().length;
    press(/Embedder/).focus();
    await user.keyboard("{Enter}");
    expect(nodes()).toHaveLength(before + 1);
    expect(panel().getByRole("heading", { name: "Embedder 2" })).toBeTruthy();
    expect(screen.getByText("Unsaved changes")).toBeTruthy();
    await user.keyboard("{Control>}z{/Control}");
    expect(nodes()).toHaveLength(before);
    expect(screen.getByText("No unsaved changes")).toBeTruthy();
    await user.keyboard("{Control>}{Shift>}z{/Shift}{/Control}");
    expect(nodes()).toHaveLength(before + 1);
  });

  it("disables a type that is at its maximum, saying why", async () => {
    const user = await open();
    const source = press(/Source documents/);
    expect(source.getAttribute("aria-disabled")).toBe("true");
    expect(source.textContent).toContain("at most 1 Source documents node");
    await user.click(source);
    expect(screen.getByRole("alert").textContent).toContain("at most 1");
  });

  it("searches labels and descriptions", async () => {
    const user = await open();
    const search = palette().getByRole("searchbox");
    await user.type(search, "vectors");
    expect(palette().queryByRole("button", { name: /Chunker/ })).toBeNull();
    expect(press(/Embedder/)).toBeTruthy();
    expect(press(/Vector store/)).toBeTruthy();
    await user.type(search, "zzz");
    expect(palette().getByText("No matching nodes")).toBeTruthy();
  });

  it("connects and disconnects from the side panel, naming both types on refusal", async () => {
    const user = await open();
    press(/Reranker/).focus();
    await user.keyboard("{Enter}");
    const to = panel().getByLabelText("Connect to");
    await user.selectOptions(to, "Generator");
    await user.click(panel().getByRole("button", { name: "Connect" }));
    expect(screen.getByRole("alert").textContent).toContain(
      "Reranker cannot connect to Generator: Generator takes one input",
    );
    // The retriever feeds the first reranker and may feed this one too.
    fireEvent.click(document.querySelector('[data-id="retriever-1"]')!);
    const added = within(panel().getByLabelText("Connect to"))
      .getByRole("option", { name: "Reranker 2" })
      .getAttribute("value")!;
    await user.selectOptions(panel().getByLabelText("Connect to"), added);
    await user.click(panel().getByRole("button", { name: "Connect" }));
    expect(screen.queryByRole("alert")).toBeNull();
    await user.click(
      panel().getByRole("button", { name: "Disconnect: To Reranker 2" }),
    );
    expect(
      panel().queryByRole("button", { name: "Disconnect: To Reranker 2" }),
    ).toBeNull();
  });

  it("deletes the selected node with its edges, and never from a field", async () => {
    const user = await open();
    const before = nodes().length;
    fireEvent.click(document.querySelector('[data-id="chunker-1"]')!);
    await user.click(screen.getByRole("button", { name: "First" }));
    await user.keyboard("{Backspace}{Delete}{Control>}z{/Control}{Escape}");
    expect(nodes()).toHaveLength(before);
    screen.getByRole("region", { name: "Canvas" }).focus();
    await user.keyboard("{Delete}");
    expect(nodes()).toHaveLength(before - 1);
    expect(screen.getByRole("button", { name: "Undo" })).toBeEnabled();
  });

  it("opens the guide for the node's technique", async () => {
    const user = await open();
    await user.click(
      node("retriever-1").getByLabelText("About the technique of Retriever"),
    );
    expect(await screen.findByRole("dialog")).toBeTruthy();
    expect(asked).toContain(
      "/api/v1/guide/strategies/hybrid?category=retrieval",
    );
    expect(
      node("embedder-1").queryByLabelText(/About/),
    ).toBeNull();
  });

  it("lists an unavailable technique with its reason and does not add it", async () => {
    const user = await open();
    await user.click(
      node("retriever-1").getByText("Add technique").closest("button")!,
    );
    const refused = screen.getByRole("menuitem", {
      name: "ADAPTIVE (unavailable: Deferred)",
    });
    expect(refused.getAttribute("aria-disabled")).toBe("true");
    await user.click(screen.getByRole("menuitem", { name: "MMR" }));
    await waitFor(() =>
      expect(node("retriever-1").getByText("MMR")).toBeTruthy(),
    );
    await user.click(
      node("retriever-1").getByLabelText("Primary: MMR"),
    );
    await user.click(
      node("retriever-1").getByLabelText("About the technique of Retriever"),
    );
    expect(asked).toContain("/api/v1/guide/strategies/mmr?category=retrieval");
  });

  it("restores the name on Escape and names an empty one", async () => {
    const user = await open();
    await user.click(screen.getByRole("button", { name: "First" }));
    await user.keyboard("Other{Escape}");
    expect(screen.getByRole("button", { name: "First" })).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "First" }));
    await user.keyboard("{Backspace}{Enter}");
    expect(
      screen.getByRole("button", { name: "Untitled Pipeline" }),
    ).toBeTruthy();
  });

  it("says which stored connections are not allowed, and keeps them", async () => {
    const user = await open({
      ...graph,
      edges: [...graph.edges!, { source: "source-1", target: "generator-1" }],
    });
    const list = screen.getByRole("region", {
      name: "Connections that are not allowed",
    });
    expect(list.textContent).toContain(
      "Source documents to Generator: Source documents cannot connect to Generator",
    );
    await user.click(
      within(list).getByRole("button", { name: /Remove connection/ }),
    );
    expect(
      screen.queryByRole("region", {
        name: "Connections that are not allowed",
      }),
    ).toBeNull();
  });

  it("clears after confirmation, and undo brings it back", async () => {
    const user = await open();
    const before = nodes().length;
    await user.click(screen.getByRole("button", { name: "Clear" }));
    await user.click(
      within(screen.getByRole("alertdialog")).getByRole("button", {
        name: "Clear",
      }),
    );
    await waitFor(() => expect(nodes()).toHaveLength(0));
    expect(screen.getByText(/Drag nodes from the palette/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(nodes()).toHaveLength(before);
  });

  it("adds a node dropped from the palette, unless its type is full", async () => {
    await open();
    const held = new Map<string, string>();
    const dataTransfer = {
      setData: (key: string, value: string) => void held.set(key, value),
      getData: (key: string) => held.get(key) ?? "",
      get types() {
        return [...held.keys()];
      },
    };
    const canvas = document.querySelector(".react-flow")!;
    const drag = (name: RegExp) => {
      held.clear();
      fireEvent.dragStart(press(name), { dataTransfer });
      fireEvent.dragOver(canvas, { dataTransfer });
      // jsdom has no DragEvent, so where it was dropped is set by hand.
      const drop = createEvent.drop(canvas, { dataTransfer });
      Object.defineProperties(drop, {
        clientX: { value: 100 },
        clientY: { value: 80 },
      });
      fireEvent(canvas, drop);
    };
    const before = nodes().length;
    drag(/Embedder/);
    expect(nodes()).toHaveLength(before + 1);
    drag(/Chunker/);
    expect(nodes()).toHaveLength(before + 1);
    expect(screen.getByRole("alert").textContent).toMatch(/at most 1 Chunker/);
  });
});
