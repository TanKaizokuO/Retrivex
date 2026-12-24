// covers: X-BEN-03, X-BEN-04
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BenchmarksView } from "@/components/bench/benchmarks-view";
import { Report } from "@/components/bench/committed-results";
import { NO_HOLDOUT } from "@/components/bench/holdout-panel";
import { ResultsTable } from "@/components/bench/results-table";
import type { BenchReport } from "@/lib/api/types";
import { failure, json } from "@/test/fixtures/auth";
import { BGE_CALIBRATION, cell } from "@/test/fixtures/bench";
import { renderWithClient } from "@/test/render";

class Observer {
  observe() {}
  unobserve() {}
  disconnect() {}
}

const fetchMock = vi.fn<(request: Request) => Promise<Response>>();

beforeEach(() => {
  vi.stubGlobal("ResizeObserver", Observer);
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

const EMPTY: BenchReport = {
  sweeps: [],
  calibrations: [BGE_CALIBRATION],
  contextual: [],
  parity: [],
  holdout: [],
  holdout_comparison: null,
  unreadable: [],
};

const COMPARISON: NonNullable<BenchReport["holdout_comparison"]> = {
  source: "heldout_comparison.json",
  metric: "mrr@10",
  embedding_model: BGE_CALIBRATION.embedder,
  rules_commit: "cda1835",
  rules_revision: 3,
  previous_rules_revision: 2,
  group_count: 4,
  groups_recommending_default: 3,
  headline_cells: 48,
  excluded: 0,
  arms: [],
  differences: [
    {
      against: "default",
      groups: 4,
      mean: -0.018611,
      interval_groups: [-0.055833, 0],
      interval_questions: null,
      won: 0,
      tied: 3,
      lost: 1,
      too_few_groups: true,
      verdict: "not_distinguished",
    },
  ],
  groups: [],
};

describe("committed results", () => {
  it("shows all four choices, a verdict that admits losing, and that nothing was held out", () => {
    render(<Report report={EMPTY} />);
    expect(
      screen.getByText(
        /worse than a random cell and worse than the fixed default/,
      ),
    ).toBeInTheDocument();
    const table = screen.getByRole("table", { name: /Four ways of choosing/ });
    for (const row of [
      "Recommender, as recommended",
      "Nearest grid cell",
      "Random cell (expected)",
      "Fixed default",
    ]) {
      expect(within(table).getByText(row)).toBeInTheDocument();
    }
    expect(within(table).getByText("0.115")).toBeInTheDocument();
    expect(within(table).getByText("0.104")).toBeInTheDocument();
    expect(within(table).getByText("Not available")).toBeInTheDocument();
    expect(screen.getByText(NO_HOLDOUT)).toBeInTheDocument();
  });

  it("names the embedder of every table", () => {
    render(<Report report={EMPTY} />);
    for (const table of screen.getAllByRole("table")) {
      expect(table.getAttribute("aria-label")).toContain(
        BGE_CALIBRATION.embedder,
      );
    }
    expect(
      screen.getAllByText(BGE_CALIBRATION.embedder).length,
    ).toBeGreaterThan(0);
  });

  it("leads with the held-out verdict: not shown to beat the default", () => {
    render(<Report report={{ ...EMPTY, holdout_comparison: COMPARISON }} />);
    expect(
      screen.getByText(
        /not shown to beat the fixed default \(−0.019 mean MRR@10/,
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("Not distinguished")).toBeInTheDocument();
    expect(screen.queryByText(NO_HOLDOUT)).toBeNull();
  });

  it("names files it could not read", () => {
    render(<Report report={{ ...EMPTY, unreadable: ["parity"] }} />);
    expect(screen.getByRole("alert")).toHaveTextContent("parity");
  });
});

describe("ResultsTable", () => {
  it("sorts by a head, keeps unknown costs last and marks the stub model", async () => {
    const user = userEvent.setup();
    render(
      <ResultsTable
        label="Cells"
        llmProvider="fake"
        cells={[
          cell("a", 0.5, null),
          cell("b", 0.9, 0.002, { label: "x · llm_pointwise" }),
          cell("c", 0.7, 0),
        ]}
      />,
    );
    const rows = () =>
      screen
        .getAllByRole("row")
        .slice(1)
        .map((row) => row.textContent);
    expect(rows()[0]).toContain("llm_pointwise");
    expect(rows()[0]).toContain("stub LLM");
    const cost = screen.getByRole("button", { name: "Cost per query" });
    await user.click(cost);
    expect(cost.closest("th")).toHaveAttribute("aria-sort", "ascending");
    expect(rows()[0]).toContain("config-c");
    expect(rows()[2]).toContain("Not available");
    await user.click(cost);
    expect(cost.closest("th")).toHaveAttribute("aria-sort", "descending");
    expect(rows()[2]).toContain("config-a");
  });
});

describe("BenchmarksView", () => {
  it("asks a signed-out visitor to sign in for their runs, without leaving the page", async () => {
    fetchMock.mockImplementation(async (request) =>
      new URL(request.url).pathname === "/api/v1/bench/report"
        ? json(EMPTY)
        : failure(401, "UNAUTHORIZED", "Not signed in"),
    );
    const { navigate } = renderWithClient(<BenchmarksView />);
    await userEvent.setup().click(screen.getByRole("tab", { name: "My runs" }));
    expect(
      await screen.findByRole("link", { name: "Sign in" }),
    ).toHaveAttribute("href", "/login?next=%2Fbenchmarks");
    expect(navigate).not.toHaveBeenCalled();
  });
});
