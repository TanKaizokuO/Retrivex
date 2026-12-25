// covers: F-UI-12, F-UI-13
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { strToU8, zipSync } from "fflate";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Project } from "@/components/project/project-view";
import {
  detail,
  documentRow,
  FakeEventSource,
  projectServer,
} from "@/test/fixtures/project";
import { renderWithClient } from "@/test/render";

vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: vi.fn() }) }));
vi.mock("@/components/ui/toast", () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

class FakeXhr {
  static all: FakeXhr[] = [];
  upload = { onprogress: null };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;
  status = 0;
  responseText = "";
  url = "";
  constructor() {
    FakeXhr.all.push(this);
  }
  open(_method: string, url: string) {
    this.url = url;
  }
  setRequestHeader() {}
  getResponseHeader() {
    return null;
  }
  send() {}
  abort() {
    this.onabort?.();
  }
  answer(status: number, body: unknown) {
    this.status = status;
    this.responseText = JSON.stringify(body);
    this.onload?.();
  }
}

let server = projectServer();

beforeEach(() => {
  server = projectServer();
  FakeXhr.all = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((request: Request) => server.fetch(request)),
  );
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const open = () => renderWithClient(<Project id="p1" />);
const DOCUMENTS = "GET /projects/p1/documents";

function show(state: "visible" | "hidden") {
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    value: state,
  });
  window.dispatchEvent(new Event("visibilitychange"));
}

describe("the file list", () => {
  it("shows why a file failed, under it, and offers to try again", async () => {
    server.documents = [
      documentRow("bad.pdf", {
        status: "failed",
        error: "The PDF has no text layer",
      }),
    ];
    open();
    const row = (await screen.findByText("The PDF has no text layer")).closest(
      "tr",
    )!;
    await userEvent
      .setup()
      .click(within(row).getByRole("button", { name: "Reprocess" }));
    await waitFor(() =>
      expect(server.count("POST /documents/d-bad.pdf/reprocess")).toBe(1),
    );
    expect(await screen.findByText("Pending")).toBeInTheDocument();
  });

  it("asks before a removal", async () => {
    open();
    const actor = userEvent.setup();
    await actor.click(
      await screen.findByRole("button", { name: "Actions for a.txt" }),
    );
    await actor.click(await screen.findByRole("menuitem", { name: "Remove" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(server.count("DELETE /projects/p1/files/d-a.txt")).toBe(0);
    await actor.click(
      within(dialog).getByRole("button", { name: "Remove file" }),
    );
    expect(await screen.findByText("No files yet")).toBeInTheDocument();
    expect(server.count("DELETE /projects/p1/files/d-a.txt")).toBe(1);
  });

  it("moves the focus on when the file that had it is removed", async () => {
    server.documents = ["a.txt", "b.txt", "c.txt"].map((name) =>
      documentRow(name),
    );
    open();
    const actor = userEvent.setup();
    const actions = (name: string) =>
      screen.getByRole("button", { name: `Actions for ${name}` });
    const remove = async (name: string, confirm = "Remove file") => {
      await actor.click(actions(name));
      await actor.click(
        await screen.findByRole("menuitem", { name: "Remove" }),
      );
      await actor.click(
        within(await screen.findByRole("alertdialog")).getByRole("button", {
          name: confirm,
        }),
      );
      await waitFor(() =>
        expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument(),
      );
    };
    await screen.findByRole("link", { name: "c.txt" });

    await remove("b.txt", "Cancel");
    await waitFor(() => expect(actions("b.txt")).toHaveFocus());

    await remove("b.txt");
    await waitFor(() => expect(actions("c.txt")).toHaveFocus());

    // The last of the list: there is no next one.
    await remove("c.txt");
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "Files" })).toHaveFocus(),
    );
  });

  it("keeps the focus in the row after Reprocess goes away", async () => {
    server.documents = [documentRow("bad.pdf", { status: "failed" })];
    open();
    await userEvent
      .setup()
      .click(await screen.findByRole("button", { name: "Reprocess" }));
    await screen.findByText("Pending");
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Actions for bad.pdf" }),
      ).toHaveFocus(),
    );
  });

  it("goes back a page when the last file of the last one is removed", async () => {
    server.documents = Array.from({ length: 101 }, (_, n) =>
      documentRow(`${n}.txt`),
    );
    server.pageSize = 100;
    open();
    const actor = userEvent.setup();
    await actor.click(
      await screen.findByRole("button", { name: "Next page" }),
    );
    await actor.click(
      await screen.findByRole("button", { name: "Actions for 100.txt" }),
    );
    await actor.click(await screen.findByRole("menuitem", { name: "Remove" }));
    await actor.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", {
        name: "Remove file",
      }),
    );
    expect(
      await screen.findByRole("link", { name: "0.txt" }),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.queryByText(/^Page /)).not.toBeInTheDocument(),
    );
  });

  it("asks before a reprocess that drops chunks", async () => {
    server.documents = [documentRow("a.txt", { chunk_count: 3 })];
    open();
    const actor = userEvent.setup();
    await actor.click(
      await screen.findByRole("button", { name: "Actions for a.txt" }),
    );
    await actor.click(
      await screen.findByRole("menuitem", { name: "Reprocess" }),
    );
    const dialog = await screen.findByRole("alertdialog");
    expect(server.count("POST /documents/d-a.txt/reprocess")).toBe(0);
    await actor.click(
      within(dialog).getByRole("button", { name: "Reprocess file" }),
    );
    await waitFor(() =>
      expect(server.count("POST /documents/d-a.txt/reprocess")).toBe(1),
    );
  });

  it("polls only while a file is processing and the tab is shown, then asks for the project once", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    server.documents = [documentRow("a.txt", { status: "processing" })];
    open();
    await screen.findByText("Processing");
    const tick = () => act(() => vi.advanceTimersByTimeAsync(2000));
    await tick();
    expect(server.count(DOCUMENTS)).toBeGreaterThanOrEqual(2);

    act(() => show("hidden"));
    const hidden = server.count(DOCUMENTS);
    await tick();
    await tick();
    expect(server.count(DOCUMENTS)).toBe(hidden);

    // Coming back to the tab asks for everything again, as on every page.
    act(() => show("visible"));
    await tick();
    const projects = server.count("GET /projects/p1");
    server.documents = [documentRow("a.txt")];
    await tick();
    await screen.findByText("Ready");
    await waitFor(() =>
      expect(server.count("GET /projects/p1")).toBe(projects + 1),
    );
    const settled = server.count(DOCUMENTS);
    await tick();
    await tick();
    expect(server.count(DOCUMENTS)).toBe(settled);
    expect(server.count("GET /projects/p1")).toBe(projects + 1);
  });
});

describe("files beyond the page shown", () => {
  it("block the runs, are waited for and end in one refresh", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    server.project = detail({ total_files: 101 });
    server.documents = Array.from({ length: 100 }, (_, n) =>
      documentRow(`${n}.txt`),
    ).concat(documentRow("late.txt", { status: "processing" }));
    server.pageSize = 100;
    open();
    const run = await screen.findByRole("button", { name: "Run chunking" });
    expect(run).toBeDisabled();
    expect(
      screen.getByText("Wait until the files are processed."),
    ).toBeInTheDocument();
    expect(
      screen.getByText("An analysis can start once the files are processed."),
    ).toBeInTheDocument();

    const tick = () => act(() => vi.advanceTimersByTimeAsync(2000));
    const asked = server.count("GET /projects/p1");
    await tick();
    await waitFor(() =>
      expect(server.count("GET /projects/p1")).toBeGreaterThan(asked),
    );
    const embedded = server.count("GET /projects/p1/chunk-status");

    server.documents[100] = documentRow("late.txt");
    await tick();
    await waitFor(() => expect(run).toBeEnabled());
    await waitFor(() =>
      expect(server.count("GET /projects/p1/chunk-status")).toBe(embedded + 1),
    );
    const settled = server.count("GET /projects/p1");
    await tick();
    await tick();
    expect(server.count("GET /projects/p1")).toBe(settled);
    expect(server.count("GET /projects/p1/chunk-status")).toBe(embedded + 1);
  });
});

describe("uploading into a project", () => {
  const text = (name: string) => new File(["abc"], name);
  const zip = () =>
    new File(
      [new Uint8Array(zipSync({ "b.txt": strToU8("b") }))],
      "docs.zip",
    );

  it.each([
    ["one file", [text("a.txt")], "/api/v1/projects/p1/documents"],
    ["one ZIP", [zip()], "/api/v1/projects/p1/documents/zip"],
    [
      "two files",
      [text("a.txt"), text("b.txt")],
      "/api/v1/projects/p1/documents/batch",
    ],
  ])("sends %s once, to its route", async (_name, files, url) => {
    open();
    await screen.findByText(/Up to 1 MB per file/);
    const actor = userEvent.setup();
    await actor.upload(screen.getByLabelText("Files to upload"), files);
    const submit = screen.getByRole("button", { name: "Upload files" });
    await waitFor(() => expect(submit).toBeEnabled());
    await actor.click(submit);
    await waitFor(() => expect(FakeXhr.all).toHaveLength(1));
    expect(FakeXhr.all[0].url).toBe(url);
  });

  it("lists what a mixed batch did not store", async () => {
    open();
    await screen.findByText(/Up to 1 MB per file/);
    const actor = userEvent.setup();
    await actor.upload(screen.getByLabelText("Files to upload"), [
      text("a.txt"),
      text("b.txt"),
    ]);
    await actor.click(screen.getByRole("button", { name: "Upload files" }));
    await waitFor(() => expect(FakeXhr.all).toHaveLength(1));
    // A second selection cannot be made while this one is being sent.
    expect(screen.getByRole("button", { name: "Choose files" })).toBeDisabled();

    act(() =>
      FakeXhr.all[0].answer(201, {
        documents: [documentRow("a.txt")],
        failed: [
          { filename: "b.txt", reason: "empty_file", message: "It is empty" },
        ],
        skipped: [],
      }),
    );
    expect(await screen.findByText("1 file uploaded")).toBeInTheDocument();
    expect(screen.getByText("b.txt: It is empty")).toBeInTheDocument();
  });
});
