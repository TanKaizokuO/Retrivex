// covers: F-UI-37
// A change to one node must not draw the others again. A node's summary is worked out once per
// drawing of it, so those calls are the count.
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { Builder } from "@/components/builder/builder";
import type { Vocabulary } from "@/lib/api/types";
import { buildLinearGraph } from "@/lib/pipeline-graph";
import rules from "@/test/fixtures/pipeline-rules.json";
import { renderWithClient } from "@/test/render";

const drawn = vi.hoisted(() => [] as string[]);
vi.mock("@/components/builder/node-info", async (original) => {
  const real =
    await original<typeof import("@/components/builder/node-info")>();
  return {
    ...real,
    nodeSummary: (...args: Parameters<typeof real.nodeSummary>) => {
      drawn.push(args[1]);
      return real.nodeSummary(...args);
    },
  };
});

const vocabulary = {
  stages: {},
  node_types: [],
  defaults: {},
  llm: { default_model: null },
} as unknown as Vocabulary;

beforeEach(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
});

afterEach(() => vi.unstubAllGlobals());

it("draws again only the node that changed", async () => {
  renderWithClient(
    <Builder
      pipeline={{ id: "p", name: "P", ...buildLinearGraph({}) }}
      rules={rules}
      vocabulary={vocabulary}
    />,
  );
  await waitFor(() =>
    expect(document.querySelectorAll(".react-flow__node")).toHaveLength(7),
  );

  drawn.length = 0;
  const palette = screen.getByRole("complementary", { name: "Node palette" });
  fireEvent.click(within(palette).getByRole("button", { name: /Reranker/ }));
  expect(drawn.length).toBeGreaterThan(0);
  expect(new Set(drawn)).toEqual(new Set(["reranker"]));

  const chunker = document.querySelector('[data-id="chunker-1"]')!;
  fireEvent.keyDown(chunker, { key: "Enter" });
  await waitFor(() => expect(chunker.className).toContain("selected"));
  drawn.length = 0;
  fireEvent.keyDown(chunker, { key: "ArrowDown" });
  expect(screen.getByText("Unsaved changes")).toBeTruthy();
  expect(new Set(drawn)).toEqual(new Set(["chunker"]));
});
