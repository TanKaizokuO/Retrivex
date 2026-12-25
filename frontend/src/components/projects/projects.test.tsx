// covers: F-UI-07, F-UI-09
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ProjectsView } from "@/components/projects/projects-view";
import { failure, json } from "@/test/fixtures/auth";
import { page, project, templates } from "@/test/fixtures/projects";
import { renderWithClient } from "@/test/render";

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
const search = vi.hoisted(() => ({ current: new URLSearchParams() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("next/navigation", () => ({
  useRouter: () => router,
  useSearchParams: () => search.current,
}));
vi.mock("@/components/ui/toast", () => ({ toast: toasts }));

const fetchMock = vi.fn<(request: Request) => Promise<Response>>();

/** The server: the projects it holds, and every change it was asked for. */
let stored = [project("Alpha"), project("Old", { status: "archived" })];
let changes: { method: string; path: string; body: unknown }[] = [];
let refuse: Response | null = null;

async function answer(request: Request): Promise<Response> {
  const url = new URL(request.url);
  const path = url.pathname.replace("/api/v1/projects", "");
  if (request.method === "GET") {
    if (path === "/templates") return json(templates);
    if (refuse) return refuse.clone();
    const items = stored.filter(
      (p) => p.status === url.searchParams.get("status"),
    );
    const number = Number(url.searchParams.get("page") ?? 1);
    const size = Number(url.searchParams.get("per_page"));
    return json(
      page(
        items.slice((number - 1) * size, number * size),
        items.length,
        number,
      ),
    );
  }
  const body = request.method === "DELETE" ? null : await request.json();
  changes.push({ method: request.method, path, body });
  if (refuse) return refuse.clone();
  const id = path.slice(1);
  if (request.method === "DELETE") {
    stored = stored.filter((p) => p.id !== id);
    return json({ message: "Project deleted" });
  }
  if (request.method === "PATCH") {
    stored = stored.map((p) => (p.id === id ? { ...p, ...body } : p));
    return json(stored.find((p) => p.id === id));
  }
  const made = project(body.name);
  stored = [made, ...stored];
  return json(made, 201);
}

beforeEach(() => {
  stored = [project("Alpha"), project("Old", { status: "archived" })];
  changes = [];
  refuse = null;
  search.current = new URLSearchParams();
  fetchMock.mockImplementation(answer);
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.resetAllMocks();
  vi.unstubAllGlobals();
});

async function openStepTwo() {
  const actor = userEvent.setup();
  await actor.click(screen.getByRole("button", { name: "New project" }));
  await actor.click(await screen.findByRole("radio", { name: /Legal Q&A/ }));
  await actor.click(screen.getByRole("button", { name: "Next" }));
  return actor;
}

async function menu(name: string, item: string) {
  const actor = userEvent.setup();
  await actor.click(
    await screen.findByRole("button", { name: `Actions for ${name}` }),
  );
  await actor.click(await screen.findByRole("menuitem", { name: item }));
  return actor;
}

describe("ProjectsView", () => {
  it("lists active projects with their counts on the tabs", async () => {
    renderWithClient(<ProjectsView />);
    expect(await screen.findByRole("link", { name: "Alpha" })).toHaveAttribute(
      "href",
      "/projects/id-Alpha",
    );
    expect(screen.queryByRole("link", { name: "Old" })).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Active/ })).toHaveTextContent("1");
    expect(screen.getByRole("tab", { name: /Archived/ })).toHaveTextContent("1");
    expect(screen.getByText("Not available")).toBeInTheDocument();
  });

  it("keeps the tab in the URL", async () => {
    renderWithClient(<ProjectsView />);
    await userEvent
      .setup()
      .click(screen.getByRole("tab", { name: /Archived/ }));
    expect(router.replace).toHaveBeenCalledWith("/projects?status=archived", {
      scroll: false,
    });
  });

  it("loads more, one page at a time", async () => {
    stored = Array.from({ length: 30 }, (_, n) => project(`p${n}`));
    renderWithClient(<ProjectsView />);
    await screen.findByRole("link", { name: "p0" });
    expect(screen.queryByRole("link", { name: "p29" })).not.toBeInTheDocument();
    await userEvent
      .setup()
      .click(screen.getByRole("button", { name: "Load more" }));
    expect(await screen.findByRole("link", { name: "p29" })).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Load more" }),
    ).not.toBeInTheDocument();
  });

  it("creates with the trimmed name and the template, then opens it", async () => {
    renderWithClient(<ProjectsView />);
    const actor = await openStepTwo();
    await actor.type(screen.getByLabelText(/^Name/), "  Leases  {Enter}");
    await waitFor(() =>
      expect(router.push).toHaveBeenCalledWith("/projects/id-Leases"),
    );
    expect(changes).toEqual([
      {
        method: "POST",
        path: "",
        body: { name: "Leases", description: null, template: "legal" },
      },
    ]);
    expect(toasts.success).toHaveBeenCalledWith("Project created");
    // The list behind has it, without a reload.
    expect(
      await screen.findByRole("link", { name: "Leases" }),
    ).toBeInTheDocument();
  });

  it("describes each template's settings", async () => {
    renderWithClient(<ProjectsView />);
    await userEvent
      .setup()
      .click(screen.getByRole("button", { name: "New project" }));
    expect(
      await screen.findByRole("radio", { name: /Legal Q&A/ }),
    ).toHaveAccessibleName(
      /Contracts and policies.*semantic, 500 characters, 75 overlap/,
    );
    expect(screen.getByRole("radio", { name: /Start blank/ })).toBeChecked();
  });

  it("sends nothing for a blank name, and Back keeps what was typed", async () => {
    renderWithClient(<ProjectsView />);
    const actor = await openStepTwo();
    await actor.type(screen.getByLabelText(/^Name/), "   {Enter}");
    expect(screen.getByLabelText(/^Name/)).toHaveAccessibleDescription(
      "Enter a name",
    );
    expect(changes).toEqual([]);

    await actor.type(screen.getByLabelText("Description"), "Notes");
    await actor.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByRole("radio", { name: /Legal Q&A/ })).toBeChecked();
    await actor.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getByLabelText("Description")).toHaveValue("Notes");

    await actor.keyboard("{Escape}");
    await actor.click(screen.getByRole("button", { name: "New project" }));
    expect(
      await screen.findByRole("radio", { name: /Start blank/ }),
    ).toBeChecked();
  });

  it("shows a refused creation in the dialog and keeps the input", async () => {
    renderWithClient(<ProjectsView />);
    const actor = await openStepTwo();
    refuse = failure(500, "INTERNAL_ERROR", "It broke");
    await actor.type(screen.getByLabelText(/^Name/), "Leases{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("It broke");
    expect(screen.getByLabelText(/^Name/)).toHaveValue("Leases");
    expect(router.push).not.toHaveBeenCalled();
    expect(toasts.error).not.toHaveBeenCalled();
  });

  it("deletes only after confirming", async () => {
    renderWithClient(<ProjectsView />);
    let actor = await menu("Alpha", "Delete");
    // The menu runs its choice a tick after it has closed.
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("all its files and chunks");
    await actor.click(
      within(dialog).getByRole("button", { name: "Cancel" }),
    );
    expect(changes).toEqual([]);

    actor = await menu("Alpha", "Delete");
    await actor.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", {
        name: "Delete project",
      }),
    );
    expect(await screen.findByText("No active projects")).toBeInTheDocument();
    expect(changes).toEqual([
      { method: "DELETE", path: "/id-Alpha", body: null },
    ]);
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Active/ })).toHaveTextContent("0");
  });

  it.each(["Delete", "Archive"])(
    "moves the focus on after %s takes a card away",
    async (choice) => {
      stored = [project("Alpha"), project("Beta")];
      renderWithClient(<ProjectsView />);
      const take = async (name: string) => {
        const actor = await menu(name, choice);
        if (choice === "Delete") {
          await actor.click(
            await screen.findByRole("button", { name: "Delete project" }),
          );
        }
        await waitFor(() =>
          expect(
            screen.queryByRole("link", { name }),
          ).not.toBeInTheDocument(),
        );
      };
      await take("Alpha");
      await waitFor(() =>
        expect(
          screen.getByRole("button", { name: "Actions for Beta" }),
        ).toHaveFocus(),
      );
      await take("Beta");
      await waitFor(() =>
        expect(
          screen.getByRole("heading", { level: 1, name: "Projects" }),
        ).toHaveFocus(),
      );
    },
  );

  it("keeps the list when a delete fails, and says why once", async () => {
    renderWithClient(<ProjectsView />);
    const actor = await menu("Alpha", "Delete");
    refuse = failure(500, "INTERNAL_ERROR", "It broke");
    await actor.click(
      await screen.findByRole("button", { name: "Delete project" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("It broke");
    expect(screen.getByRole("alertdialog")).toBeInTheDocument();
    expect(toasts.error).not.toHaveBeenCalled();
  });

  it("toasts a failed archive and leaves the project in place", async () => {
    renderWithClient(<ProjectsView />);
    await screen.findByRole("link", { name: "Alpha" });
    refuse = failure(404, "NOT_FOUND", "Project not found");
    // The lists can still be read: only the change is refused.
    fetchMock.mockImplementation(async (request) => {
      if (request.method === "PATCH") return refuse!.clone();
      const held = refuse;
      refuse = null;
      const response = await answer(request);
      refuse = held;
      return response;
    });
    await menu("Alpha", "Archive");
    await waitFor(() => expect(toasts.error).toHaveBeenCalledTimes(1));
    expect(toasts.error.mock.calls[0][0].message).toBe("Project not found");
    expect(screen.getByRole("link", { name: "Alpha" })).toBeInTheDocument();
    expect(toasts.success).not.toHaveBeenCalled();
  });

  it("offers Unarchive on the archived tab", async () => {
    search.current = new URLSearchParams("status=archived");
    renderWithClient(<ProjectsView />);
    await menu("Old", "Unarchive");
    expect(await screen.findByText("No archived projects")).toBeInTheDocument();
    expect(changes).toEqual([
      { method: "PATCH", path: "/id-Old", body: { status: "active" } },
    ]);
    expect(screen.getByRole("tab", { name: /Active/ })).toHaveTextContent("2");
  });

  it("tells an error from an empty list, and Retry asks again", async () => {
    stored = [];
    refuse = failure(500, "INTERNAL_ERROR", "It broke");
    renderWithClient(<ProjectsView />);
    expect(await screen.findByRole("alert")).toHaveTextContent("It broke");
    expect(screen.queryByText("No active projects")).not.toBeInTheDocument();
    refuse = null;
    await userEvent.setup().click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("No active projects")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("renders a name as text, never as markup", async () => {
    stored = [project("<img src=x onerror=alert(1)>")];
    const { container } = renderWithClient(<ProjectsView />);
    expect(
      await screen.findByRole("link", { name: "<img src=x onerror=alert(1)>" }),
    ).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
  });
});
