import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DashboardView } from "@/components/dashboard/dashboard-view";
import { failure, json } from "@/test/fixtures/auth";
import { page, project } from "@/test/fixtures/projects";
import { renderWithClient } from "@/test/render";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
}));

const fetchMock = vi.fn<(request: Request) => Promise<Response>>();

const stats = {
  status: "active",
  projects: 3,
  files: 1234,
  chunks: 0,
  document_types: 2,
};

function serve(totals: () => Response, list: () => Response) {
  fetchMock.mockImplementation(async (request) =>
    new URL(request.url).pathname.endsWith("/stats") ? totals() : list(),
  );
}

beforeEach(() => vi.stubGlobal("fetch", fetchMock));
afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("DashboardView", () => {
  it("shows the totals and the recent projects of one scope", async () => {
    serve(
      () => json(stats),
      () => json(page([project("Alpha", { total_files: 4 })])),
    );
    renderWithClient(<DashboardView />);
    expect(await screen.findByText("1.2k")).toBeInTheDocument();
    const row = (await screen.findByRole("link", { name: "Alpha" })).closest(
      "tr",
    )!;
    expect(within(row).getByText("4")).toBeInTheDocument();
    const urls = fetchMock.mock.calls.map(([r]) => new URL(r.url));
    expect(urls.map((u) => u.searchParams.get("status"))).toEqual([
      "active",
      "active",
    ]);
    expect(urls.map((u) => u.searchParams.get("per_page"))).toContain("5");
    expect(screen.getByRole("link", { name: "View all" })).toHaveAttribute(
      "href",
      "/projects",
    );
  });

  it("keeps the list when the totals fail, and Retry asks for them again", async () => {
    let broken = true;
    serve(
      () =>
        broken ? failure(500, "INTERNAL_ERROR", "No totals") : json(stats),
      () => json(page([project("Alpha")])),
    );
    renderWithClient(<DashboardView />);
    expect(await screen.findByRole("alert")).toHaveTextContent("No totals");
    expect(
      await screen.findByRole("link", { name: "Alpha" }),
    ).toBeInTheDocument();
    broken = false;
    await userEvent.setup().click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("1.2k")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("offers to create a project when there is none", async () => {
    serve(
      () => json({ ...stats, projects: 0, files: 0 }),
      () => json(page([])),
    );
    renderWithClient(<DashboardView />);
    expect(await screen.findByText("No projects yet")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Create a project" }),
    ).toBeInTheDocument();
  });

  it("never shows the empty state for a failed load", async () => {
    serve(
      () => json(stats),
      () => failure(500, "INTERNAL_ERROR", "No list"),
    );
    renderWithClient(<DashboardView />);
    expect(await screen.findByRole("alert")).toHaveTextContent("No list");
    expect(screen.queryByText("No projects yet")).not.toBeInTheDocument();
  });
});
