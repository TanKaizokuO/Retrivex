// covers: F-UI-23
// covers: F-UI-20, F-UI-21, F-UI-22
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AnalyzeView } from "@/components/analysis/analyze-view";
import type { CorpusAnalysis } from "@/lib/api/types";
import {
  brokenFile,
  corpus,
  corpusFile,
  envelope,
  FakeXhr,
  fileAnalysis,
} from "@/test/fixtures/analyze";
import { json } from "@/test/fixtures/auth";
import { vocabulary } from "@/test/fixtures/project";
import { renderWithClient } from "@/test/render";

const features = vi.hoisted(() => ({
  BUILDER_READY: false,
  VISUALIZER_READY: true,
}));
vi.mock("@/lib/features", () => features);
const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));
const errors = vi.hoisted(() => vi.fn<(message: unknown) => void>());
vi.mock("@/components/ui/toast", () => ({
  toast: { error: errors, success: vi.fn() },
}));
const toasts = () =>
  errors.mock.calls.map(([e]) =>
    typeof e === "string" ? e : (e as Error).message,
  );

const sent: { method: string; path: string; body?: unknown }[] = [];

beforeEach(() => {
  sent.length = 0;
  features.BUILDER_READY = false;
  FakeXhr.all = [];
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      const path = new URL(request.url).pathname;
      if (path === "/api/v1/vocabulary") return json(vocabulary);
      const body = request.method === "POST" ? await request.json() : undefined;
      sent.push({ method: request.method, path, body });
      return json({ id: path === "/api/v1/pipelines" ? "pl1" : "p1" }, 201);
    }),
  );
});
afterEach(() => {
  push.mockReset();
  errors.mockReset();
  vi.unstubAllGlobals();
});

const text = (name: string) => new File(["words"], name);

async function page() {
  const view = renderWithClient(<AnalyzeView />);
  await screen.findByText(/Up to 1 MB per file/);
  return { ...view, actor: userEvent.setup() };
}

/** Picks the files, presses Analyse and returns the request. */
async function send(actor: ReturnType<typeof userEvent.setup>, files: File[]) {
  const before = FakeXhr.all.length;
  await actor.upload(screen.getByLabelText("Files to upload"), files);
  await actor.click(await screen.findByRole("button", { name: "Analyse" }));
  await waitFor(() => expect(FakeXhr.all).toHaveLength(before + 1));
  return FakeXhr.all[before];
}

const answer = (xhr: FakeXhr, status: number, body: unknown) =>
  act(async () => xhr.answer(status, body));

async function corpusShown(result: CorpusAnalysis = corpus()) {
  const view = await page();
  const xhr = await send(view.actor, [text("a.txt"), text("b.txt")]);
  await answer(xhr, 200, result);
  await screen.findByRole("heading", { name: "Corpus analysis" });
  return view;
}

describe("AnalyzeView: what is sent", () => {
  it("sends one file once, with the chosen priority and budget", async () => {
    const { actor } = await page();
    await actor.selectOptions(screen.getByLabelText("Priority"), "speed");
    await actor.selectOptions(screen.getByLabelText("Budget"), "free");
    const xhr = await send(actor, [text("a.txt")]);
    expect(xhr.url).toBe("/api/v1/analyze?priority=speed&budget=free");
    expect(xhr.names("file")).toEqual(["a.txt"]);
    expect(FakeXhr.all).toHaveLength(1);
    expect(screen.getByRole("cell", { name: "Pending" })).toBeInTheDocument();
    act(() => xhr.progress(40));
    expect(screen.getByRole("cell", { name: "Uploading" })).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toHaveAttribute(
      "aria-valuenow",
      "40",
    );
    act(() => xhr.progress(100));
    expect(screen.getByRole("cell", { name: "Analysing" })).toBeInTheDocument();
    expect(screen.getByText(/Time elapsed/)).toBeInTheDocument();
  });

  it.each([
    ["two files", [text("a.txt"), text("b.txt")], ["a.txt", "b.txt"]],
    ["one ZIP", [new File(["z"], "docs.zip")], ["docs.zip"]],
  ])("sends %s to the corpus route once", async (_, picked, names) => {
    const { actor } = await page();
    await actor.upload(screen.getByLabelText("Files to upload"), picked);
    await actor.click(await screen.findByRole("button", { name: "Analyse" }));
    await waitFor(() => expect(FakeXhr.all).toHaveLength(1));
    expect(FakeXhr.all[0].url).toBe(
      "/api/v1/analyze/corpus?priority=accuracy&budget=moderate",
    );
    expect(FakeXhr.all[0].names("files")).toEqual(names);
  });

  it("gives the focus back to Choose files after Dismiss", async () => {
    const { actor } = await page();
    const choose = screen.getByRole("button", { name: "Choose files" });
    await answer(await send(actor, [text("a.txt")]), 200, fileAnalysis());
    await screen.findByRole("dialog");
    await actor.keyboard("{Escape}");
    await waitFor(() => expect(choose).toHaveFocus());
    await answer(
      await send(actor, [text("a.txt"), text("b.txt")]),
      200,
      corpus(),
    );
    await actor.click(await screen.findByRole("button", { name: "Dismiss" }));
    expect(choose).toHaveFocus();
  });

  it("sends the same file again when it is picked again", async () => {
    const { actor } = await page();
    await answer(await send(actor, [text("a.txt")]), 200, fileAnalysis());
    await actor.click(await screen.findByRole("button", { name: "Dismiss" }));
    await send(actor, [text("a.txt")]);
    expect(FakeXhr.all).toHaveLength(2);
  });

  it("aborts on Cancel and can send again", async () => {
    const { actor } = await page();
    const xhr = await send(actor, [text("a.txt")]);
    await actor.click(screen.getByRole("button", { name: "Cancel analysis" }));
    expect(xhr.aborted).toBe(true);
    expect(screen.getByText("The analysis was cancelled.")).toBeInTheDocument();
    // An answer that arrives all the same is not shown.
    await answer(xhr, 200, fileAnalysis());
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(errors).not.toHaveBeenCalled();
    await actor.click(screen.getByRole("button", { name: "Analyse again" }));
    await waitFor(() => expect(FakeXhr.all).toHaveLength(2));
    expect(FakeXhr.all[1].names("file")).toEqual(["a.txt"]);
  });

  it("says why an analysis failed and returns to idle", async () => {
    const { actor } = await page();
    await answer(
      await send(actor, [text("a.txt")]),
      422,
      envelope("No text could be extracted"),
    );
    expect(toasts()).toEqual(["Analysis failed: No text could be extracted"]);
    expect(screen.getByRole("alert")).toHaveTextContent(
      "No text could be extracted",
    );
    expect(screen.getByRole("cell", { name: "Error" })).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Cancel analysis" }),
    ).not.toBeInTheDocument();
    expect(screen.getByLabelText("Files to upload")).toBeEnabled();
  });
});

describe("AnalyzeView: the report", () => {
  async function report(over = {}) {
    const view = await page();
    await answer(
      await send(view.actor, [text("a.txt")]),
      200,
      fileAnalysis(over),
    );
    return { ...view, dialog: await screen.findByRole("dialog") };
  }
  const fact = (dialog: HTMLElement, term: string) =>
    within(dialog).getByText(term, { selector: "dt" }).nextElementSibling!
      .textContent;

  it("shows the figures and the recommendation", async () => {
    const { dialog } = await report();
    expect(fact(dialog, "Type")).toBe("legal");
    expect(fact(dialog, "Vocabulary richness")).toBe("51.2%");
    expect(fact(dialog, "Average paragraph length")).toBe("42.5 words");
    expect(fact(dialog, "Headings")).toBe("Yes");
    expect(fact(dialog, "Tables")).toBe("No");
    expect(fact(dialog, "Method")).toBe("Sentence");
    expect(fact(dialog, "Chunk size")).toBe("800 characters");
    // The method is one the API's vocabulary knows.
    expect(
      vocabulary.stages.chunking.map((technique) => technique.label),
    ).toContain(fact(dialog, "Method"));
  });

  it("says Not available for a missing confidence and N/A for a zero", async () => {
    const { dialog } = await report({
      confidence_score: null,
      structure: {
        has_headings: false,
        has_tables: false,
        has_code_blocks: false,
        hierarchy_depth: 0,
        avg_paragraph_length: 0,
      },
      density: null,
      reasoning: null,
    });
    expect(fact(dialog, "Type confidence")).toBe("Not available");
    expect(fact(dialog, "Structure depth")).toBe("N/A");
    expect(fact(dialog, "Vocabulary richness")).toBe("N/A");
    expect(dialog).not.toHaveTextContent("NaN");
  });

  it("hides Continue and explains when no recommendation was made", async () => {
    const { dialog } = await report({
      pipeline_recommendation: { status: "failed", error: "Rules failed" },
      choices: null,
    });
    expect(within(dialog).getByRole("alert")).toHaveTextContent("Rules failed");
    expect(
      within(dialog).queryByRole("button", { name: /Continue/ }),
    ).not.toBeInTheDocument();
    // No invented defaults.
    expect(dialog).not.toHaveTextContent(/600|Chunk size/);
  });

  it("uploads the file once and opens the visualizer with the settings", async () => {
    const { actor, dialog } = await report();
    const next = within(dialog).getByRole("button", {
      name: "Continue to the visualizer",
    });
    await actor.dblClick(next);
    await waitFor(() => expect(FakeXhr.all).toHaveLength(2));
    const upload = FakeXhr.all[1];
    expect(upload.url).toBe("/api/v1/documents");
    expect(upload.names("file")).toEqual(["a.txt"]);
    expect(next).toHaveTextContent("Uploading...");
    await answer(upload, 201, { id: "d9" });
    expect(push).toHaveBeenCalledExactlyOnceWith(
      "/visualizer?documentId=d9&method=sentence&size=800&overlap=100&autorun=1",
    );
    expect(FakeXhr.all).toHaveLength(2);
  });

  it("stays and says why when the upload fails", async () => {
    const { actor, dialog } = await report();
    await actor.click(within(dialog).getByRole("button", { name: /Continue/ }));
    await waitFor(() => expect(FakeXhr.all).toHaveLength(2));
    await answer(FakeXhr.all[1], 413, envelope("File too large"));
    expect(toasts()).toEqual(["Upload failed: File too large"]);
    expect(push).not.toHaveBeenCalled();
    expect(
      within(dialog).getByRole("button", {
        name: "Continue to the visualizer",
      }),
    ).toBeEnabled();
  });
});

describe("AnalyzeView: the corpus card", () => {
  it("shows the counts, each type and each error", async () => {
    await corpusShown(
      corpus(
        [
          corpusFile("a.txt"),
          corpusFile("b.txt"),
          corpusFile("c.md", { document_type: "technical" }),
          brokenFile("d.txt", "The file is empty"),
        ],
        { confidence_score: null },
      ),
    );
    const fact = (term: string) =>
      screen.getByText(term, { selector: "dt" }).nextElementSibling!
        .textContent;
    expect(fact("Files")).toBe("4");
    expect(fact("Analysed")).toBe("3");
    expect(fact("Failed")).toBe("1");
    expect(fact("Type confidence")).toBe("Not available");
    expect(fact("Files per type")).toBe("legal: 2, technical: 1");
    expect(fact("Found")).toBe("Headings");
    const rows = screen.getAllByRole("row");
    expect(rows[1]).toHaveTextContent("d.txtError: The file is empty");
    expect(document.body).not.toHaveTextContent("NaN");
    expect(
      screen.queryByRole("button", { name: "Build pipeline" }),
    ).not.toBeInTheDocument();
  });

  it("offers neither Save nor Build when every file failed", async () => {
    features.BUILDER_READY = true;
    await corpusShown(
      corpus([brokenFile("a.txt", "Empty"), brokenFile("b.txt", "Empty")], {
        error: "No file could be analysed",
        choices: null,
        pipeline_recommendation: null,
        document_type: null,
      }),
    );
    expect(screen.getByRole("alert")).toHaveTextContent(
      "No file could be analysed",
    );
    expect(
      screen.queryByRole("button", { name: /Save as project|Build pipeline/ }),
    ).not.toBeInTheDocument();
    expect(toasts()).toEqual(["Analysis failed: No file could be analysed"]);
  });

  it("saves once: one project, one upload of the same files", async () => {
    const { actor } = await corpusShown();
    await actor.dblClick(
      screen.getByRole("button", { name: "Save as project" }),
    );
    await waitFor(() => expect(FakeXhr.all).toHaveLength(2));
    const upload = FakeXhr.all[1];
    expect(upload.url).toBe("/api/v1/projects/p1/documents/batch");
    expect(upload.names("files")).toEqual(["a.txt", "b.txt"]);
    await answer(upload, 201, { documents: [{}, {}], failed: [], skipped: [] });
    expect(push).toHaveBeenCalledExactlyOnceWith("/projects/p1");
    expect(sent.filter((r) => r.path === "/api/v1/projects")).toHaveLength(1);
    expect(FakeXhr.all).toHaveLength(2);
    expect(
      screen.queryByRole("button", { name: "Save as project" }),
    ).not.toBeInTheDocument();
  });

  it("lists what could not be saved and links to the project", async () => {
    const { actor } = await corpusShown();
    await actor.click(screen.getByRole("button", { name: "Save as project" }));
    await waitFor(() => expect(FakeXhr.all).toHaveLength(2));
    await answer(FakeXhr.all[1], 201, {
      documents: [{}],
      failed: [{ filename: "b.txt", reason: "x", message: "Too short" }],
      skipped: [],
    });
    expect(
      screen.getByRole("list", { name: "Files not saved" }),
    ).toHaveTextContent("b.txt: Too short");
    expect(
      screen.getByRole("link", { name: /Open the project/ }),
    ).toHaveAttribute("href", "/projects/p1");
    expect(push).not.toHaveBeenCalled();
    expect(sent.map((r) => r.method)).toEqual(["POST"]);
  });

  it("removes the project when nothing arrived, and can try again", async () => {
    const { actor } = await corpusShown();
    await actor.click(screen.getByRole("button", { name: "Save as project" }));
    await waitFor(() => expect(FakeXhr.all).toHaveLength(2));
    await answer(FakeXhr.all[1], 422, envelope("No file could be ingested"));
    expect(screen.getByText(/nothing was saved/)).toBeInTheDocument();
    expect(sent.map((r) => r.method)).toEqual(["POST", "DELETE"]);
    expect(
      screen.getByRole("button", { name: "Save as project" }),
    ).toBeEnabled();
    expect(screen.queryByRole("link", { name: /Open the project/ })).toBeNull();
  });

  it("saves first and then builds a pipeline from the recommendation", async () => {
    features.BUILDER_READY = true;
    const { actor } = await corpusShown();
    await actor.click(screen.getByRole("button", { name: "Build pipeline" }));
    await waitFor(() => expect(FakeXhr.all).toHaveLength(2));
    await answer(FakeXhr.all[1], 201, {
      documents: [{}, {}],
      failed: [],
      skipped: [],
    });
    await waitFor(() => expect(push).toHaveBeenCalledWith("/pipelines/pl1"));
    expect(push).toHaveBeenCalledOnce();
    expect(sent.map((r) => r.path)).toEqual([
      "/api/v1/projects",
      "/api/v1/pipelines",
    ]);
    expect(sent[1].body).toMatchObject({ project_id: "p1" });
  });
});
