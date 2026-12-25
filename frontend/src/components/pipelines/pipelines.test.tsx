// covers: F-UI-33
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { PipelinesView } from "@/components/pipelines/pipelines-view";
import { failure, json } from "@/test/fixtures/auth";
import { renderWithClient } from "@/test/render";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

const summary = (id: string, over: Record<string, unknown> = {}) => ({
  id,
  name: `Pipeline ${id}`,
  project_id: null,
  status: "draft",
  node_count: 7,
  updated_at: "2026-01-01T00:00:00Z",
  created_at: "2026-01-01T00:00:00Z",
  description: "",
  version: 1,
  preset_id: null,
  ...over,
});

let items: ReturnType<typeof summary>[];
let sent: { method: string; url: string; body: string }[];
let refuse: boolean;

beforeEach(() => {
  items = [
    summary("a", { name: "<img src=x>", project_id: "pr1" }),
    summary("b", { project_id: "gone", status: "completed" }),
  ];
  sent = [];
  refuse = false;
  push.mockClear();
  vi.stubGlobal("fetch", async (input: Request) => {
    const url = new URL(input.url);
    const body = input.method === "GET" ? "" : await input.text();
    if (input.method !== "GET") {
      sent.push({ method: input.method, url: url.pathname, body });
    }
    if (url.pathname === "/api/v1/projects") {
      return json({
        items: [{ id: "pr1", name: "Manuals" }],
        total: 1,
        page: 1,
        per_page: 100,
      });
    }
    if (input.method === "DELETE") {
      if (refuse) return failure(409, "conflict", "It is running.");
      items = items.filter((p) => !url.pathname.endsWith(`/${p.id}`));
      return new Response(null, { status: 204 });
    }
    if (input.method === "POST") return json({ id: "new" }, 201);
    return json({ items, total: items.length, page: 1, per_page: 20 });
  });
});

afterEach(() => vi.unstubAllGlobals());

const row = async (name: string) =>
  (await screen.findByRole("link", { name })).closest("tr") as HTMLElement;

describe("pipelines list", () => {
  it("shows name as text, project, status and node count", async () => {
    renderWithClient(<PipelinesView />);
    const first = await row("<img src=x>");
    await within(first).findByText("Manuals");
    expect(within(first).getByText("Draft")).toBeInTheDocument();
    expect(within(first).getByText("7")).toBeInTheDocument();
    expect(first.querySelector("img")).toBeNull();
    expect(
      within(await row("Pipeline b")).getByText("Another project"),
    ).toBeInTheDocument();
  });

  it("creates an empty pipeline and opens it", async () => {
    const user = userEvent.setup();
    renderWithClient(<PipelinesView />);
    await user.click(screen.getByRole("button", { name: "New pipeline" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/pipelines/new"));
    expect(JSON.parse(sent[0].body)).toMatchObject({
      name: "Untitled Pipeline",
      nodes: [],
      edges: [],
    });
  });

  it("deletes after confirmation, and shows a refusal in the dialog", async () => {
    const user = userEvent.setup();
    renderWithClient(<PipelinesView />);
    await user.click(
      await screen.findByRole("button", { name: "Delete Pipeline b" }),
    );
    expect(sent).toHaveLength(0);
    refuse = true;
    const dialog = screen.getByRole("alertdialog");
    await user.click(
      within(dialog).getByRole("button", { name: "Delete pipeline" }),
    );
    await within(dialog).findByText("It is running.");
    refuse = false;
    await user.click(
      within(dialog).getByRole("button", { name: "Delete pipeline" }),
    );
    await waitFor(() =>
      expect(screen.queryByRole("link", { name: "Pipeline b" })).toBeNull(),
    );
  });
});
