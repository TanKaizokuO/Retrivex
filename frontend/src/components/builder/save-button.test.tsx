// covers: F-UI-56
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { BuilderContext, type BuilderEnv } from "@/components/builder/context";
import { SaveButton } from "@/components/builder/save-button";
import { createBuilderStore } from "@/components/builder/store";
import type { Vocabulary } from "@/lib/api/types";
import { buildLinearGraph } from "@/lib/pipeline-graph";
import { failure, json } from "@/test/fixtures/auth";
import rules from "@/test/fixtures/pipeline-rules.json";
import { renderWithClient } from "@/test/render";

const said = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  dismiss: vi.fn(),
}));
vi.mock("sonner", () => ({ toast: said }));

const pipeline = {
  id: "p",
  name: "P",
  updated_at: "2026-01-01T00:00:00Z",
  ...buildLinearGraph({}),
};
const patches: unknown[] = [];
let answer: (body: Record<string, unknown>) => Promise<Response> | Response;

beforeEach(() => {
  patches.length = 0;
  said.success.mockReset();
  said.error.mockReset();
  said.dismiss.mockReset();
  vi.stubGlobal("fetch", async (request: Request) => {
    const body = await request.json();
    patches.push(body);
    return answer(body);
  });
});
afterEach(() => vi.unstubAllGlobals());

function open() {
  const store = createBuilderStore(pipeline);
  const env: BuilderEnv = {
    store,
    rules,
    vocabulary: {} as Vocabulary,
    openGuide: () => {},
  };
  renderWithClient(
    <BuilderContext value={env}>
      <SaveButton />
    </BuilderContext>,
  );
  return store;
}

const save = () => fireEvent.click(screen.getByRole("button", { name: "Save" }));
const stored = (body: Record<string, unknown>) =>
  json({ ...pipeline, ...body, updated_at: "2026-01-02T00:00:00Z" });

it("keeps the edits and never says Saved when the save fails", async () => {
  answer = () => failure(500, "INTERNAL_ERROR", "Nothing was stored");
  const store = open();
  store.getState().updateConfig("chunker-1", { overlap: 1 });
  save();
  await waitFor(() => expect(said.error).toHaveBeenCalled());
  expect(said.error.mock.calls[0][0]).toContain("Nothing was stored");
  expect(said.success).not.toHaveBeenCalled();
  expect(store.getState().dirty).toBe(true);
  expect(screen.getByText("Not saved. Nothing was stored")).toBeInTheDocument();
});

it("sends nodes, edges, name and settings, and leaves an edit made meanwhile unsaved", async () => {
  let release!: () => void;
  const held = new Promise<void>((resolve) => (release = resolve));
  answer = async (body) => {
    await held;
    return stored(body);
  };
  const store = open();
  store.getState().updateConfig("chunker-1", { overlap: 1 });
  save();
  await waitFor(() => expect(patches).toHaveLength(1));
  expect(Object.keys(patches[0] as object).sort()).toEqual([
    "edges",
    "name",
    "nodes",
    "settings",
  ]);
  // A second press while it is under way sends nothing.
  save();
  store.getState().updateConfig("chunker-1", { overlap: 2 });
  release();
  await waitFor(() => expect(said.success).toHaveBeenCalledWith("Saved"));
  expect(patches).toHaveLength(1);
  expect(store.getState().dirty).toBe(true);
});

it("asks before it replaces a version saved elsewhere, and can load that one", async () => {
  answer = stored;
  const store = open();
  store.getState().updateConfig("chunker-1", { overlap: 1 });
  store.getState().syncServer({
    ...pipeline,
    name: "Theirs",
    updated_at: "2026-02-01T00:00:00Z",
  });
  save();
  expect(screen.getByRole("dialog")).toHaveTextContent("changed elsewhere");
  expect(patches).toHaveLength(0);
  fireEvent.click(
    screen.getByRole("button", { name: "Load the other version" }),
  );
  expect(store.getState()).toMatchObject({
    name: "Theirs",
    dirty: false,
    stale: false,
  });
});

it("takes back the warning of a page left while the save was under way", async () => {
  answer = stored;
  const store = open();
  store.getState().updateConfig("chunker-1", { overlap: 1 });
  save();
  await waitFor(() => expect(said.dismiss).toHaveBeenCalledWith("unsaved-p"));
});
