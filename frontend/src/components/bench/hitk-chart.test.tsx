// covers: X-BEN-03
import { render, waitFor } from "@testing-library/react";
import { cloneElement, type ReactElement } from "react";
import { describe, expect, it, vi } from "vitest";

import { HitKChart } from "@/components/bench/hitk-chart";
import { ParetoChart } from "@/components/bench/pareto-chart";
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
      <HitKChart cells={[cell("a", 0.5, 0)]} />,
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

describe("hidden charts", () => {
  it("leave no keyboard stop inside what a screen reader does not see", async () => {
    vi.stubGlobal(
      "ResizeObserver",
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    const cells = [cell("a", 0.5, 0)];
    const { container } = render(
      <>
        <HitKChart cells={cells} />
        <ParetoChart cells={cells} />
      </>,
    );
    await waitFor(() =>
      expect(
        container.querySelectorAll("[aria-hidden] svg.recharts-surface").length,
      ).toBeGreaterThan(1),
    );
    expect(
      container.querySelectorAll(
        '[aria-hidden] [tabindex]:not([tabindex="-1"])',
      ),
    ).toHaveLength(0);
    vi.unstubAllGlobals();
  });
});
