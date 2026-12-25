// covers: F-UI-02
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { isActive, Nav } from "@/components/nav";
import { failure, json, user } from "@/test/fixtures/auth";
import { renderWithClient } from "@/test/render";

const pathname = vi.hoisted(() => vi.fn<() => string>());
vi.mock("next/navigation", () => ({ usePathname: pathname }));

const fetchMock = vi.fn<(request: Request) => Promise<Response>>();

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  pathname.mockReturnValue("/projects/42");
});

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("isActive", () => {
  it("matches whole segments", () => {
    expect(isActive("/projects", "/projects")).toBe(true);
    expect(isActive("/projects/42", "/projects")).toBe(true);
    expect(isActive("/projects-old", "/projects")).toBe(false);
    expect(isActive(null, "/projects")).toBe(false);
  });
});

describe("Nav", () => {
  it("marks the current section and links to every area", async () => {
    fetchMock.mockImplementation(async () => json(user));
    renderWithClient(<Nav />);
    const main = screen.getByRole("navigation", { name: "Main" });
    const links = within(main).getAllByRole("link");
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      "/dashboard",
      "/projects",
      "/analyze",
      "/visualizer",
      "/pipelines",
      "/benchmarks",
      "/guide",
    ]);
    const current = links.filter((link) => link.hasAttribute("aria-current"));
    expect(current.map((link) => link.textContent)).toEqual(["Projects"]);
    expect(
      await screen.findByRole("button", { name: `Account: ${user.email}` }),
    ).toBeInTheDocument();
  });

  it("offers sign-in without redirecting, one control per link", async () => {
    fetchMock.mockImplementation(async () =>
      failure(401, "AUTHENTICATION_REQUIRED", "Sign in"),
    );
    const { navigate, container } = renderWithClient(<Nav />);
    const signIn = await screen.findByRole("link", { name: "Sign in" });
    expect(signIn).toHaveAttribute("href", "/login");
    expect(screen.getByRole("button", { name: "Theme" })).toBeInTheDocument();
    expect(navigate).not.toHaveBeenCalled();
    expect(container.querySelector("a button, a a, button a")).toBeNull();
  });

  it("signs out, forgetting the account before it leaves", async () => {
    const assign = vi.fn<(url: string) => void>();
    vi.stubGlobal("location", { origin: window.location.origin, assign });
    fetchMock.mockImplementation(async (request) =>
      request.url.endsWith("/logout") ? json({ message: "Logged out" }) : json(user),
    );
    const { client } = renderWithClient(<Nav />);
    const actor = userEvent.setup();
    await actor.click(
      await screen.findByRole("button", { name: `Account: ${user.email}` }),
    );
    expect(client.getQueryCache().getAll()).not.toHaveLength(0);
    let cached = -1;
    assign.mockImplementation(() => {
      cached = client.getQueryCache().getAll().length;
    });
    await actor.click(screen.getByRole("menuitem", { name: "Sign out" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("/"));
    expect(cached).toBe(0);
  });
});
