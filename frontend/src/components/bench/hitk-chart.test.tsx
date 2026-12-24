// covers: X-BEN-03
import { render, waitFor } from "@testing-library/react";
import { cloneElement, type ReactElement } from "react";
import { describe, expect, it, vi } from "vitest";

import { HitKChart } from "@/components/bench/hitk-chart";
import { cell } from "@/test/fixtures/bench";

// jsdom has no layout, so the chart is given a size instead of measuring one.
vi.mock("recharts", async (importOriginal) => ({
  ...(await importOriginal<typeof import("recharts")>()),
  ResponsiveContainer: ({
    children,
  }: {
    children: ReactElement<{ width: number; height: number }>;
  }) => cloneElement(children, { width: 600, height: 260 }),
}));

describe("HitKChart", () => {
  it("lists the cut-offs in the legend in the order of the bars", async () => {
    const { container } = render(
      <HitKChart cells={[cell("a", 0.5, 0)]} llmProvider={null} />,
    );
    await waitFor(() =>
      expect(
        [...container.querySelectorAll(".recharts-legend-item")].map(
          (item) => item.textContent,
        ),
      ).toEqual(["hit@1", "hit@3", "hit@5", "hit@10"]),
    );
  });
});
