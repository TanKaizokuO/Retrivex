// covers: X-BEN-03 (review F4)
import { focusManager } from "@tanstack/react-query";
import { act, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { MyRuns } from "@/components/bench/my-runs";
import { RunDialog } from "@/components/bench/run-dialog";
import type { BenchmarkSummary, Dataset, Project } from "@/lib/api/types";
import { json } from "@/test/fixtures/auth";
import { renderWithClient } from "@/test/render";

const fetchMock = vi.fn<(request: Request) => Promise<Response>>();

beforeEach(() => vi.stubGlobal("fetch", fetchMock));
afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  focusManager.setFocused(undefined);
});

const PROJECT = { id: "p1", name: "Mine" } as Project;

function page<T>(items: T[], total = items.length) {
  return { items, total, page: 1, per_page: 100 };
}

function dataset(id: string, project_id: string | null): Dataset {
  return {
    id,
    project_id,
    name: id,
    description: null,
    source: "imported",
    item_count: 3,
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
  };
}

function dialog(projectsNote?: string) {
  return (
    <RunDialog
      open
      onOpenChange={() => {}}
      projects={[PROJECT]}
      projectsNote={projectsNote}
      initialProject="p1"
      onStarted={() => {}}
    />
  );
}

describe("run dialog", () => {
  it("asks for the chosen project's datasets, with the unassigned ones", async () => {
    const asked: URLSearchParams[] = [];
    fetchMock.mockImplementation(async (request) => {
      asked.push(new URL(request.url).searchParams);
      return json(page([dataset("old-one-of-mine", "p1")], 140));
    });
    renderWithClient(dialog("Only the 1 most recently updated projects are listed."));
    expect(
      await screen.findByRole("option", { name: /old-one-of-mine/ }),
    ).toBeInTheDocument();
    expect(asked[0].get("project_id")).toBe("p1");
    expect(asked[0].get("include_unassigned")).toBe("true");
    expect(screen.getByText(/Only 1 of 140 datasets are listed/)).toBeVisible();
    expect(
      screen.getByText("Only the 1 most recently updated projects are listed."),
    ).toBeVisible();
  });

  it("says that a list was cut when it shows no dataset too", async () => {
    fetchMock.mockImplementation(async () => json(page([], 140)));
    renderWithClient(dialog());
    expect(
      await screen.findByText(/This project has no dataset/),
    ).toBeInTheDocument();
    expect(screen.getByText(/Only 0 of 140 datasets are listed/)).toBeVisible();
  });
});

function run(
  id: string,
  status: BenchmarkSummary["status"],
  done: number,
): BenchmarkSummary {
  return {
    id,
    project_id: "p1",
    name: id,
    status,
    completed_queries: done,
    total_queries: 3,
    created_at: "2026-12-01T00:00:00Z",
  } as BenchmarkSummary;
}

describe("run list", () => {
  it("refreshes while a run is unfinished and the tab is shown, then stops", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let state = run("new run", "pending", 0);
    let lists = 0;
    fetchMock.mockImplementation(async (request) => {
      if (new URL(request.url).pathname === "/api/v1/projects") {
        return json(page([PROJECT], 101));
      }
      lists += 1;
      return json(page([state]));
    });
    renderWithClient(<MyRuns />);
    const table = await screen.findByRole("table", { name: "Benchmark runs" });
    expect(within(table).getByText("0 of 3")).toBeInTheDocument();
    expect(
      screen.getByText("Only the 1 most recently updated projects are listed."),
    ).toBeInTheDocument();

    act(() => focusManager.setFocused(false));
    const hidden = lists;
    await act(() => vi.advanceTimersByTimeAsync(20_000));
    expect(lists).toBe(hidden);

    state = run("new run", "running", 2);
    act(() => focusManager.setFocused(true));
    await act(() => vi.advanceTimersByTimeAsync(4_000));
    expect(within(table).getByText("2 of 3")).toBeInTheDocument();

    state = run("new run", "completed", 3);
    await act(() => vi.advanceTimersByTimeAsync(4_000));
    await waitFor(() =>
      expect(within(table).getByText("3 of 3")).toBeInTheDocument(),
    );
    const finished = lists;
    await act(() => vi.advanceTimersByTimeAsync(20_000));
    expect(lists).toBe(finished);
    // The user did not select it.
    expect(screen.queryByRole("region", { name: "Selected run" })).toBeNull();
  });
});
