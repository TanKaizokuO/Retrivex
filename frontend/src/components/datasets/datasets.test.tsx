// covers: X-BEN-01, X-BEN-02
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Dataset } from "@/components/datasets/dataset-view";
import { editedItem } from "@/components/datasets/item-editor";
import type { DatasetDetail, GoldenItem } from "@/lib/api/types";
import { failure, json } from "@/test/fixtures/auth";
import { renderWithClient } from "@/test/render";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  useParams: () => ({ id: "d1" }),
}));

const fetchMock = vi.fn<(request: Request) => Promise<Response>>();

beforeEach(() => vi.stubGlobal("fetch", fetchMock));
afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

function item(id: string, source: GoldenItem["source"]): GoldenItem {
  return {
    id,
    group: "policy",
    question: `Question ${id} <b>bold</b>`,
    answer: "",
    evidence: ["A quote of at least twenty five characters."],
    doc: "handbook.md",
    source,
    kind: null,
    spans: [{ doc: "handbook.md", start: 0, end: 43 }],
  };
}

const DATASET: DatasetDetail = {
  id: "d1",
  project_id: null,
  name: "Mixed",
  description: null,
  source: "imported",
  item_count: 2,
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
  items: [item("one", "curated"), item("two", "synthetic")],
  unresolved: [],
};

describe("dataset page", () => {
  it("labels each item and the dataset, and shows markup as text", async () => {
    fetchMock.mockImplementation(async () => json(DATASET));
    renderWithClient(<Dataset id="d1" />);
    const items = await screen.findByRole("list", { name: "Items" });
    const [first, second] = within(items).getAllByRole("listitem");
    expect(within(first).getByText("Curated")).toBeInTheDocument();
    expect(within(second).getByText("Synthetic")).toBeInTheDocument();
    expect(screen.getByText("Imported")).toBeInTheDocument();
    expect(screen.queryByText("Curated (agent-written)")).toBeNull();
    expect(within(first).getByText("Question one <b>bold</b>")).toBeVisible();
  });

  it("deletes one item by writing the rest, from a fresh read", async () => {
    let body: { items: GoldenItem[] } | undefined;
    let reads = 0;
    fetchMock.mockImplementation(async (request) => {
      if (request.method === "PATCH") {
        body = await request.json();
        return json({ ...DATASET, items: body!.items, item_count: 1 });
      }
      reads += 1;
      return json(DATASET);
    });
    const user = userEvent.setup();
    renderWithClient(<Dataset id="d1" />);
    await user.click(
      await screen.findByRole("button", { name: "Delete item one" }),
    );
    await user.click(screen.getByRole("button", { name: "Delete item" }));
    await waitFor(() => expect(body).toBeDefined());
    expect(body!.items).toEqual([DATASET.items[1]]);
    expect(reads).toBe(2);
  });

  it("uses the not-found state for another user's dataset", async () => {
    fetchMock.mockImplementation(async () =>
      failure(404, "NOT_FOUND", "Dataset not found"),
    );
    renderWithClient(<Dataset id="d1" />);
    expect(
      await screen.findByRole("link", { name: "Go to datasets" }),
    ).toBeInTheDocument();
  });
});

describe("editedItem", () => {
  const before = item("one", "curated");
  const fields = {
    group: "policy",
    question: "New question",
    answer: "",
    doc: "handbook.md",
    evidence: before.evidence,
  };

  it("keeps the spans while the quotes and document stand, and drops them after", () => {
    expect(editedItem(before, fields).spans).toEqual(before.spans);
    expect(editedItem(before, { ...fields, doc: "other.md" }).spans).toEqual(
      [],
    );
    expect(editedItem(before, { ...fields, evidence: [] }).spans).toEqual([]);
  });
});
