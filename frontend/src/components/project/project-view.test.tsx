// covers: F-UI-10, F-UI-11
// covers: F-UI-17
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Project } from "@/components/project/project-view";
import { failure } from "@/test/fixtures/auth";
import { detail, FakeEventSource, projectServer } from "@/test/fixtures/project";
import { renderWithClient } from "@/test/render";

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));
vi.mock("@/components/ui/toast", () => ({ toast: toasts }));

let server = projectServer();

beforeEach(() => {
  server = projectServer();
  vi.stubGlobal(
    "fetch",
    vi.fn((request: Request) => server.fetch(request)),
  );
  vi.stubGlobal("EventSource", FakeEventSource);
});

afterEach(() => {
  vi.resetAllMocks();
  vi.unstubAllGlobals();
});

const open = () => renderWithClient(<Project id="p1" />);
const title = () =>
  screen.findByRole("heading", { level: 1, name: "Contracts" });

describe("the project page", () => {
  it("says a project is not found for a 404", async () => {
    server.project = null;
    open();
    expect(
      await screen.findByRole("heading", { name: "Project not found" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to projects" })).toHaveAttribute(
      "href",
      "/projects",
    );
  });

  it.each([
    ["a server error", () => failure(500, "INTERNAL", "It broke")],
    ["a network error", () => Promise.reject(new TypeError("offline"))],
  ])("offers Retry after %s", async (_name, answer) => {
    server.refuse["GET /projects/p1"] = answer;
    open();
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect(screen.queryByText("Project not found")).not.toBeInTheDocument();
    delete server.refuse["GET /projects/p1"];
    await userEvent.setup().click(retry);
    expect(await title()).toBeInTheDocument();
  });

  it("shows what the project holds", async () => {
    server.project = detail({ total_files: 3, total_chunks: 1234 });
    open();
    await title();
    expect(screen.getByText("Chunks", { selector: "dt" }))
      .toHaveProperty("nextElementSibling.textContent", "1.2k");
    expect(
      await screen.findByRole("link", { name: "a.txt" }),
    ).toHaveAttribute("href", "/visualizer?documentId=d-a.txt");
  });

  it("keeps the page and what was typed over a refetch", async () => {
    const { client } = open();
    const size = await screen.findByLabelText("Chunk size (characters)");
    const actor = userEvent.setup();
    await actor.clear(size);
    await actor.type(size, "900");

    server.refuse["GET /projects/p1"] = () =>
      failure(500, "INTERNAL", "It broke");
    await act(() => client.invalidateQueries());
    expect(await screen.findByText("It broke")).toBeInTheDocument();
    expect(await title()).toBeInTheDocument();
    expect(screen.getByLabelText("Chunk size (characters)")).toBe(size);
    expect(size).toHaveValue(900);
    expect(screen.queryByText("Loading the project")).not.toBeInTheDocument();
  });

  it("archives in place, and then takes no changes", async () => {
    open();
    await title();
    await userEvent
      .setup()
      .click(screen.getByRole("button", { name: "Archive" }));
    expect(
      await screen.findByRole("button", { name: "Unarchive" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Status", { selector: "dt" }).nextElementSibling,
    ).toHaveTextContent(
      "Archived",
    );
    expect(screen.queryByText("Loading the project")).not.toBeInTheDocument();
    expect(server.bodies).toEqual([{ status: "archived" }]);

    expect(screen.getByRole("button", { name: "Choose files" })).toBeDisabled();
    expect(
      await screen.findByRole("button", { name: "Run chunking" }),
    ).toBeDisabled();
    // Said at the upload and at the run.
    expect(screen.getAllByText("Unarchive to make changes.")).toHaveLength(2);
    // Reading stays.
    expect(screen.getByRole("link", { name: "a.txt" })).toBeInTheDocument();
  });

  it("deletes only once confirmed, and asks for nothing of it afterwards", async () => {
    const { client } = open();
    await title();
    const actor = userEvent.setup();
    await actor.click(screen.getByRole("button", { name: "Delete project" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(server.count("DELETE /projects/p1")).toBe(0);
    expect(router.replace).not.toHaveBeenCalled();

    await actor.click(
      within(dialog).getByRole("button", { name: "Delete project" }),
    );
    await waitFor(() =>
      expect(router.replace).toHaveBeenCalledWith("/projects"),
    );
    await act(() => client.invalidateQueries());
    const after = server.requests.slice(
      server.requests.indexOf("DELETE /projects/p1") + 1,
    );
    expect(after.filter((line) => line.includes("/projects/p1"))).toEqual([]);
    expect(screen.queryByText("Project not found")).not.toBeInTheDocument();
  });

  it("stays on the page when the deletion fails", async () => {
    server.refuse["DELETE /projects/p1"] = () =>
      failure(500, "INTERNAL", "Not now");
    open();
    await title();
    const actor = userEvent.setup();
    await actor.click(screen.getByRole("button", { name: "Delete project" }));
    const dialog = await screen.findByRole("alertdialog");
    await actor.click(
      within(dialog).getByRole("button", { name: "Delete project" }),
    );
    expect(await within(dialog).findByText("Not now")).toBeInTheDocument();
    expect(router.replace).not.toHaveBeenCalled();
  });

  it("lists every stored setting, nested ones indented", async () => {
    server.project = detail({
      corpus_config: {
        chunking: { method: "recursive", chunk_size: 512, overlap: 0 },
        embedding_model: "retrivex-hash-384",
      },
    });
    open();
    await title();
    const card = screen.getByRole("region", { name: "Corpus settings" });
    expect(card).toHaveTextContent("Chunk size512");
    expect(card).toHaveTextContent("Overlap0");
    expect(card).toHaveTextContent("Embedding modelretrivex-hash-384");
  });
});
