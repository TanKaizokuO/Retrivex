// covers: F-UI-13, F-UI-14, F-UI-15
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Project } from "@/components/project/project-view";
import { analysis, profile, selection } from "@/test/fixtures/analysis";
import { failure, json } from "@/test/fixtures/auth";
import {
  detail,
  FakeEventSource,
  job,
  projectServer,
} from "@/test/fixtures/project";
import { renderWithClient } from "@/test/render";

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => router }));
vi.mock("@/components/ui/toast", () => ({ toast: toasts }));
vi.mock("@/lib/features", () => ({ BUILDER_READY: true }));

let server = projectServer();
let pipelines: Record<string, unknown>[] = [];

beforeEach(() => {
  server = projectServer();
  pipelines = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      if (!request.url.endsWith("/api/v1/pipelines")) {
        return server.fetch(request);
      }
      pipelines.push((await request.json()) as Record<string, unknown>);
      return json({ id: "pl1" }, 201);
    }),
  );
  vi.stubGlobal("EventSource", FakeEventSource);
});

afterEach(() => {
  vi.resetAllMocks();
  vi.unstubAllGlobals();
});

async function open() {
  renderWithClient(<Project id="p1" />);
  const run = await screen.findByRole("button", { name: /^Analyse/ });
  return { run, actor: userEvent.setup() };
}

const inline = (over: Record<string, unknown> = {}) => ({
  status: "ok",
  analyzed_count: 1,
  failed_count: 0,
  file_count: 1,
  analyzed_at: "2026-01-02T03:04:05Z",
  files: [],
  ...over,
});

const finish = (status: string, over: Record<string, unknown>) =>
  act(() => FakeEventSource.latest.emit(status, { status, ...over }));

const region = (name: string) => screen.getByRole("region", { name });
const ai = () => screen.getByRole("button", { name: /^Run AI analysis/ });

describe("the analysis panel", () => {
  it("cannot run without files", async () => {
    server.project = detail({ total_files: 0 });
    server.documents = [];
    const { run } = await open();
    expect(run).toBeDisabled();
    expect(ai()).toBeDisabled();
    expect(
      screen.getByText("Upload files before running an analysis."),
    ).toBeInTheDocument();
  });

  it("cannot run when archived, and says why", async () => {
    server.project = detail({ status: "archived" });
    const { run } = await open();
    expect(run).toBeDisabled();
    expect(
      screen.getByText(
        "This project is archived. Unarchive it to run an analysis.",
      ),
    ).toBeInTheDocument();
  });

  it("says a stub answers when no model is configured", async () => {
    await open();
    expect(
      screen.getByText(/No model is configured\. A stub will answer/),
    ).toBeInTheDocument();
    expect(
      screen.queryByLabelText("Model for the AI analysis"),
    ).not.toBeInTheDocument();
  });

  it("shows an inline answer and keeps the button to run again", async () => {
    server.refuse["POST /projects/p1/analyze"] = () => {
      server.project = detail({ analysis_result: analysis() });
      return json(inline());
    };
    const { run, actor } = await open();
    await actor.click(run);
    expect(await screen.findByText("Analysis finished")).toBeInTheDocument();
    expect(screen.getByText("1 of 1 files analysed.")).toBeInTheDocument();
    expect(
      await screen.findByRole("button", { name: "Analyse again" }),
    ).toBeEnabled();
    expect(FakeEventSource.all.some((s) => s.url.includes("job-7"))).toBe(
      false,
    );
  });

  it("follows a job for a 202", async () => {
    server.refuse["POST /projects/p1/analyze"] = () =>
      json({ job_id: "job-7" }, 202);
    const { run, actor } = await open();
    await actor.click(run);
    await screen.findByRole("progressbar", { name: "Analysis" });
    expect(run).toBeDisabled();
    expect(ai()).toBeDisabled();
    finish("completed", {
      result: inline({
        status: "failed",
        error: "No file could be analysed",
        analyzed_count: 0,
        failed_count: 1,
        files: [{ filename: "a.txt", error: "No text" }],
      }),
    });
    expect(screen.getByText("Analysis failed")).toBeInTheDocument();
    expect(screen.getByText("a.txt: No text")).toBeInTheDocument();
    expect(run).toBeEnabled();
  });

  it("follows a run that was going when the page was loaded", async () => {
    server.jobs = [job({ id: "ai-1", kind: "project.ai_analyze" })];
    renderWithClient(<Project id="p1" />);
    await screen.findByRole("progressbar", { name: "AI analysis" });
    server.jobs = [];
    finish("failed", { error: "The model call failed" });
    expect(screen.getByText("The model call failed")).toBeInTheDocument();
    expect(toasts.error).toHaveBeenCalledWith("AI Analysis Failed");
    expect(ai()).toBeEnabled();
  });

  it("attaches to the job a 409 names", async () => {
    server.refuse["POST /projects/p1/ai-analyze"] = () =>
      json(
        {
          error: {
            code: "ALREADY_EXISTS",
            message: "An analysis is already running",
            request_id: "r1",
            details: { id: "job-9" },
          },
        },
        409,
      );
    const { actor } = await open();
    await actor.click(ai());
    await screen.findByRole("progressbar", { name: "AI analysis" });
    expect(FakeEventSource.latest.url).toBe("/api/v1/jobs/job-9/events");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("follows the analysis a 409 names", async () => {
    server.refuse["POST /projects/p1/analyze"] = () =>
      json(
        {
          error: {
            code: "ALREADY_EXISTS",
            message: "An analysis is already running",
            request_id: "r1",
            details: { id: "job-9" },
          },
        },
        409,
      );
    const { run, actor } = await open();
    await actor.click(run);
    await screen.findByRole("progressbar", { name: "Analysis" });
    expect(FakeEventSource.latest.url).toBe("/api/v1/jobs/job-9/events");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows the wait of a 429 and does not try again", async () => {
    server.refuse["POST /projects/p1/ai-analyze"] = () => {
      const response = failure(429, "RATE_LIMITED", "Too many model calls");
      response.headers.set("Retry-After", "60");
      return response;
    };
    const { actor } = await open();
    await actor.click(ai());
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Too many model calls");
    expect(alert).toHaveTextContent("Try again in 60 seconds.");
    expect(server.count("POST /projects/p1/ai-analyze")).toBe(1);
    expect(ai()).toBeEnabled();
  });
});

describe("the recommendation", () => {
  it.each([
    [{}, /No recommendation yet/],
    [{ analysis_outdated: true }, /made by an older version and cannot/],
    [
      {
        analysis_result: analysis({
          recommendation: { status: "failed", error: "No rule applied" },
        }),
      },
      /No rule applied/,
    ],
    [
      { analysis_result: analysis({ choices: null }) },
      /has no runnable settings/,
    ],
  ])("has no diagram and no build without choices", async (over, text) => {
    server.project = detail(over);
    await open();
    expect(screen.getByText(text)).toBeInTheDocument();
    expect(
      screen.queryByRole("list", { name: "Recommended pipeline steps" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Build this pipeline" }),
    ).not.toBeInTheDocument();
  });

  it("draws the choices and builds a pipeline from them", async () => {
    server.project = detail({ analysis_result: analysis() });
    const { actor } = await open();
    const diagram = screen.getByRole("list", {
      name: "Recommended pipeline steps",
    });
    expect(diagram).toHaveTextContent("Your data");
    expect(diagram).toHaveTextContent("800 characters, overlap 100");
    expect(diagram).toHaveTextContent("RAG ready");
    await actor.click(
      screen.getByRole("button", { name: "Build this pipeline" }),
    );
    await waitFor(() =>
      expect(router.push).toHaveBeenCalledWith("/pipelines/pl1"),
    );
    expect(pipelines[0]).toMatchObject({
      name: "Contracts pipeline",
      project_id: "p1",
      settings: { origin: { kind: "recommendation" } },
    });
    expect(pipelines[0].nodes).toContainEqual(
      expect.objectContaining({
        type: "chunker",
        config: expect.objectContaining({ chunk_size: 800, overlap: 100 }),
      }),
    );
  });

  it("names what an addition runs as, in its own stage", async () => {
    const stored = analysis();
    if (stored.recommendation.status === "ok") {
      const { chunking } = stored.recommendation.stages;
      chunking.augmentations = [
        {
          ...chunking.primary,
          id: "parent_child",
          executes_as: "retrieval:hybrid",
        },
      ];
    }
    server.project = detail({ analysis_result: stored });
    await open();
    expect(region("Chunking recommendation")).toHaveTextContent(
      "Runs as Hybrid (retrieval).",
    );
  });

  it("gives rank, regret and note together, and the why-not list on demand", async () => {
    server.project = detail({ analysis_result: analysis() });
    const { actor } = await open();
    const measured = region("Benchmark measurement");
    expect(measured).toHaveTextContent("Rank 3 of 24 configurations by mrr@10");
    expect(measured).toHaveTextContent("Regret 0.042");
    expect(measured).toHaveTextContent("not independent validation");
    expect(measured).toHaveTextContent(
      "does not show that these settings do better than the default",
    );
    expect(measured).not.toHaveTextContent(/\bbest\b/i);
    expect(region("Estimates")).toHaveTextContent("Not available");
    const reason = screen.getByText(/Little repetition/);
    expect(reason).not.toBeVisible();
    await actor.click(screen.getByText("Why not the others (1)"));
    expect(reason).toBeVisible();
  });
});

describe("the AI analysis", () => {
  it("labels a fallback and an outdated selection", async () => {
    server.project = detail({
      content_profile: profile(),
      analysis_result: analysis({ ai_selection: selection() }),
    });
    await open();
    const card = region("Content profile");
    expect(card).toHaveTextContent("this one comes from the rules");
    expect(card).toHaveTextContent("legal contracts");
    expect(card).toHaveTextContent("cross document");
    const chosen = region("AI selection");
    expect(chosen).toHaveTextContent("so the rules filled in");
    expect(chosen).toHaveTextContent("Stub LLM");
    expect(chosen).toHaveTextContent("The documents changed");
    expect(
      within(chosen).getByRole("region", { name: "Chunking selection" }),
    ).toHaveTextContent("Sentence");
    expect(
      screen.getByRole("button", { name: "Run AI analysis again" }),
    ).toBeEnabled();
  });
});

describe("an analysis and the documents", () => {
  const changed = /The documents changed since this analysis/;
  const unknown = /not known whether the documents changed/;

  it.each([
    // One file swapped for another: the counts are the same.
    ["changed", true, changed, unknown],
    ["stored without saying what it read", null, unknown, changed],
  ])("says so when they are %s", async (_name, value, shown, absent) => {
    server.project = detail({
      analysis_result: analysis(),
      analysis_documents_changed: value,
    });
    await open();
    expect(screen.getByText(shown)).toBeInTheDocument();
    expect(screen.queryByText(absent)).not.toBeInTheDocument();
  });

  it.each([
    [{ analysis_result: analysis(), analysis_documents_changed: false }],
    [{ analysis_result: null, analysis_documents_changed: null }],
  ])("says nothing when there is nothing to say", async (over) => {
    server.project = detail(over);
    await open();
    expect(screen.queryByText(changed)).not.toBeInTheDocument();
    expect(screen.queryByText(unknown)).not.toBeInTheDocument();
  });
});

describe("when running analyses cannot be looked up", () => {
  it("starts none until they can", async () => {
    server.refuse["GET /jobs"] = () => failure(500, "INTERNAL", "It broke");
    const { run, actor } = await open();
    const card = region("Analysis");
    const retry = await within(card).findByRole("button", { name: "Retry" });
    expect(run).toBeDisabled();
    expect(ai()).toBeDisabled();
    delete server.refuse["GET /jobs"];
    await actor.click(retry);
    await waitFor(() => expect(run).toBeEnabled());
    expect(ai()).toBeEnabled();
  });
});
