// covers: X-BEN-01, X-BEN-02
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Dataset } from "@/components/datasets/dataset-view";
import { ImportDialog } from "@/components/datasets/import-dialog";
import { editedItem } from "@/components/datasets/item-editor";
import type { DatasetDetail, GoldenItem } from "@/lib/api/types";
import { failure, json } from "@/test/fixtures/auth";
import { renderWithClient } from "@/test/render";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  useParams: () => ({ id: "d1" }),
}));

const fetchMock = vi.fn<(request: Request) => Promise<Response>>();

const uploads = vi.hoisted(
  () =>
    [] as {
      signal?: AbortSignal;
      finish: (dataset: unknown) => void;
    }[],
);
vi.mock("@/lib/api/upload", () => ({
  uploadFiles: (
    _path: string,
    _field: string,
    _files: File[],
    options: { signal?: AbortSignal },
  ) =>
    new Promise((resolve, reject) => {
      uploads.push({ signal: options.signal, finish: resolve });
      options.signal?.addEventListener("abort", () =>
        reject(new DOMException("The upload was cancelled.", "AbortError")),
      );
    }),
}));

beforeEach(() => vi.stubGlobal("fetch", fetchMock));
afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
  uploads.length = 0;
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

/** The server's dataset, which PATCH changes, and the bodies it was sent. */
function server(initial: DatasetDetail = DATASET) {
  const state = {
    data: initial,
    patches: [] as { items: GoldenItem[] }[],
    /** Holds the next PATCH back until called; null answers at once. */
    hold: false,
    release: (() => {}) as (response?: Response) => void,
  };
  fetchMock.mockImplementation(async (request) => {
    if (request.method !== "PATCH") return json(state.data);
    const body = (await request.json()) as { items: GoldenItem[] };
    state.patches.push(body);
    if (state.hold) {
      const refused = await new Promise<Response | undefined>((resolve) => {
        state.release = resolve;
      });
      if (refused) return refused;
    }
    state.data = { ...state.data, items: body.items };
    return json(state.data);
  });
  return state;
}

async function openEditor(user: ReturnType<typeof userEvent.setup>) {
  renderWithClient(<Dataset id="d1" />);
  await user.click(
    await screen.findByRole("button", { name: "Edit item one" }),
  );
  return screen.findByRole("dialog", { name: "Edit item" });
}

const answerBox = () =>
  screen.getByRole("textbox", { name: "Expected answer", hidden: true });
const editor = () => screen.queryByText("Edit item");
const question = () =>
  screen.queryByRole("alertdialog", { name: "Discard your changes?" });

describe("item editor (review F4)", () => {
  const ways = {
    Escape: (user: ReturnType<typeof userEvent.setup>) =>
      user.keyboard("{Escape}"),
    Cancel: (user: ReturnType<typeof userEvent.setup>) =>
      user.click(screen.getByRole("button", { name: "Cancel" })),
    Close: (user: ReturnType<typeof userEvent.setup>) =>
      user.click(screen.getByRole("button", { name: "Close" })),
    "a click outside": (user: ReturnType<typeof userEvent.setup>) =>
      user.click(document.querySelector<HTMLElement>(".bg-scrim")!),
  };

  it.each(Object.keys(ways) as (keyof typeof ways)[])(
    "asks before %s throws typed text away",
    async (way) => {
      server();
      const user = userEvent.setup({ pointerEventsCheck: 0 });
      await openEditor(user);
      await user.type(answerBox(), "LONG TYPED TEXT");
      await ways[way](user);
      expect(question()).toBeInTheDocument();
      await user.click(
        within(question()!).getByRole("button", { name: "Cancel" }),
      );
      expect(question()).toBeNull();
      expect(answerBox()).toHaveValue("LONG TYPED TEXT");

      await ways[way](user);
      await user.click(
        screen.getByRole("button", { name: "Discard changes" }),
      );
      await waitFor(() => expect(editor()).toBeNull());
      // The keyboard is back where the editor was opened from.
      await waitFor(() =>
        expect(
          screen.getByRole("button", { name: "Edit item one" }),
        ).toHaveFocus(),
      );
    },
  );

  it("leaves the focus on Edit while the item is read, so it can return there", async () => {
    server();
    const answer = fetchMock.getMockImplementation()!;
    let release = () => {};
    const user = userEvent.setup();
    renderWithClient(<Dataset id="d1" />);
    const edit = await screen.findByRole("button", { name: "Edit item one" });
    fetchMock.mockImplementation(async (request) => {
      await new Promise<void>((resolve) => {
        release = resolve;
      });
      return answer(request);
    });
    await user.click(edit);
    // A disabled button would lose the focus, and the dialog could not give it back.
    expect(edit).toHaveAttribute("aria-disabled", "true");
    expect(edit).not.toBeDisabled();
    await user.click(edit);
    act(() => release());
    await screen.findByRole("dialog", { name: "Edit item" });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("closes without a question when nothing was changed", async () => {
    server();
    const user = userEvent.setup();
    await openEditor(user);
    await user.keyboard("{Escape}");
    expect(question()).toBeNull();
    await waitFor(() => expect(editor()).toBeNull());
  });

  it("cannot be closed while a save runs, and closes when it ends", async () => {
    const state = server();
    state.hold = true;
    const user = userEvent.setup();
    await openEditor(user);
    await user.type(answerBox(), "typed");
    await user.click(screen.getByRole("button", { name: "Save item" }));
    await waitFor(() => expect(state.patches).toHaveLength(1));
    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(question()).toBeNull();
    expect(editor()).toBeInTheDocument();
    expect(answerBox()).toHaveAttribute("readonly");
    act(() => state.release());
    await waitFor(() => expect(editor()).toBeNull());
  });

  it("keeps the text and shows the error when a save fails", async () => {
    const state = server();
    state.hold = true;
    const user = userEvent.setup();
    await openEditor(user);
    await user.type(answerBox(), "typed");
    await user.click(screen.getByRole("button", { name: "Save item" }));
    await waitFor(() => expect(state.patches).toHaveLength(1));
    act(() =>
      state.release(failure(400, "BAD_REQUEST", "Item ids must be unique")),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Item ids must be unique",
    );
    expect(answerBox()).toHaveValue("typed");
  });

  it("saves nothing when the item was changed meanwhile, and offers the current version", async () => {
    const state = server();
    const user = userEvent.setup();
    await openEditor(user);
    await user.type(answerBox(), "mine");
    const [one, two] = DATASET.items;
    state.data = {
      ...DATASET,
      items: [{ ...one, question: "FIXED IN ANOTHER TAB" }, two],
    };
    await user.click(screen.getByRole("button", { name: "Save item" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /changed meanwhile, so nothing was saved/,
    );
    expect(state.patches).toEqual([]);
    expect(answerBox()).toHaveValue("mine");

    await user.click(
      screen.getByRole("button", { name: "Load the current version" }),
    );
    expect(screen.getByRole("textbox", { name: /^Question/ })).toHaveValue(
      "FIXED IN ANOTHER TAB",
    );
    expect(answerBox()).toHaveValue("");
    await user.type(answerBox(), "mine again");
    await user.click(screen.getByRole("button", { name: "Save item" }));
    await waitFor(() => expect(state.patches).toHaveLength(1));
    expect(state.patches[0].items[0]).toMatchObject({
      question: "FIXED IN ANOTHER TAB",
      answer: "mine again",
    });
  });

  it("says that the item was deleted meanwhile and keeps the text", async () => {
    const state = server();
    const user = userEvent.setup();
    await openEditor(user);
    await user.type(answerBox(), "mine");
    state.data = { ...DATASET, items: [DATASET.items[1]] };
    await user.click(screen.getByRole("button", { name: "Save item" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That item has been deleted; nothing was saved.",
    );
    expect(state.patches).toEqual([]);
    expect(answerBox()).toHaveValue("mine");
  });

  it("saves over a change to another item, and over spans found again", async () => {
    const state = server();
    const user = userEvent.setup();
    await openEditor(user);
    await user.type(answerBox(), "mine");
    const [one, two] = DATASET.items;
    const spans = [{ doc: "handbook.md", start: 7, end: 50 }];
    state.data = {
      ...DATASET,
      items: [
        { ...one, spans },
        { ...two, question: "Changed elsewhere" },
      ],
    };
    await user.click(screen.getByRole("button", { name: "Save item" }));
    await waitFor(() => expect(state.patches).toHaveLength(1));
    expect(state.patches[0].items).toEqual([
      { ...one, answer: "mine", spans },
      { ...two, question: "Changed elsewhere" },
    ]);
  });
});

describe("import (review F4)", () => {
  function form(onImported: (dataset: DatasetDetail) => void) {
    function Harness() {
      const [open, setOpen] = useState(true);
      return (
        <ImportDialog
          open={open}
          onOpenChange={setOpen}
          projects={[]}
          initialProject=""
          onImported={onImported}
        />
      );
    }
    return <Harness />;
  }

  async function choose(user: ReturnType<typeof userEvent.setup>) {
    await user.upload(
      screen.getByLabelText(/JSONL file/),
      new File(["{}"], "d.jsonl"),
    );
    // jsdom counts a chosen file as missing, so the button's own submit is blocked there.
    return screen.getByRole("button", { name: "Import" }).closest("form")!;
  }

  it.each(["{Escape}", "Cancel"])(
    "aborts the upload on %s and goes nowhere",
    async (way) => {
      const onImported = vi.fn();
      const user = userEvent.setup();
      renderWithClient(form(onImported));
      const chosen = await choose(user);
      act(() => void fireEvent.submit(chosen));
      await waitFor(() => expect(uploads).toHaveLength(1));
      if (way === "Cancel") {
        await user.click(screen.getByRole("button", { name: "Cancel" }));
      } else {
        await user.keyboard(way);
      }
      expect(uploads[0].signal?.aborted).toBe(true);
      await act(async () => uploads[0].finish(DATASET));
      expect(onImported).not.toHaveBeenCalled();
    },
  );

  it("sends the file once when the form is submitted twice", async () => {
    const onImported = vi.fn();
    const user = userEvent.setup();
    renderWithClient(form(onImported));
    const submit = await choose(user);
    act(() => {
      fireEvent.submit(submit);
      fireEvent.submit(submit);
    });
    await waitFor(() => expect(uploads).toHaveLength(1));
    await act(async () => uploads[0].finish(DATASET));
    await waitFor(() => expect(onImported).toHaveBeenCalledTimes(1));
    expect(uploads).toHaveLength(1);
  });
});
