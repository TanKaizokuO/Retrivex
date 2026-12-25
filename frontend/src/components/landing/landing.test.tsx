// covers: F-UI-04
// covers: F-UI-05
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import Home from "@/app/page";
import type { BenchReport, BenchSummary } from "@/lib/api/types";
import { FakeXhr, fileAnalysis } from "@/test/fixtures/analyze";
import { failure, json, user } from "@/test/fixtures/auth";
import { BGE_CALIBRATION } from "@/test/fixtures/bench";
import { vocabulary } from "@/test/fixtures/project";
import { renderWithClient } from "@/test/render";

const push = vi.fn();
const replace = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace }),
}));

const summary = {
  name: "demo",
  environment: {
    generated_at: "2026-03-04T10:00:00+00:00",
    embedding_providers: { "retrivex-hash-384": "retrivex" },
    llm_provider: "fake",
    label_source: "agent-curated (not human labels)",
    golden_counts: { total: 41 },
    in_sample: true,
  },
  cells: 24,
  failed_cells: 0,
  best: {
    id: "c1",
    label: "sentence-512-64|retrivex-hash-384|hybrid|none",
    status: "ok",
    metrics: { "mrr@10": 0.8125 },
    latency_ms: 4,
    cost: 0,
    stub_llm: false,
  },
  pareto_front: [],
  configs: [],
} as unknown as BenchSummary;

const report = {
  calibrations: [
    {
      ...BGE_CALIBRATION,
      choices: BGE_CALIBRATION.choices.map((choice) => ({
        ...choice,
        mean_regret: choice.key === "recommended" ? 0.21 : 0.07,
      })),
    },
  ],
  holdout: [],
  holdout_comparison: null,
} as unknown as BenchReport;

let answers: Record<string, () => Response>;

beforeEach(() => {
  answers = {
    "/api/v1/auth/me": () => failure(401, "UNAUTHORIZED", "Sign in"),
    "/api/v1/bench/summary": () => json(summary),
    "/api/v1/bench/report": () => json(report),
    "/api/v1/vocabulary": () => json(vocabulary),
  };
  FakeXhr.all = [];
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      const answer = answers[new URL(request.url).pathname];
      return answer ? answer() : failure(404, "NOT_FOUND", "Nothing here");
    }),
  );
});
afterEach(() => {
  push.mockReset();
  replace.mockReset();
  vi.unstubAllGlobals();
});

const heading = () => screen.getByRole("heading", { level: 1 }).textContent;

describe("landing page", () => {
  it("offers sign-in to a visitor, without a redirect", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    renderWithClient(<Home />);
    // Neither set of actions before the account is known.
    expect(screen.queryByRole("link", { name: "Sign in" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Analyse a file" })).toBeNull();
    expect(
      await screen.findByRole("link", { name: "Sign in" }),
    ).toHaveAttribute("href", "/login");
    expect(
      screen.getByRole("link", { name: "See the benchmark" }),
    ).toHaveAttribute("href", "/benchmarks");
    expect(heading()).toBe("Build and benchmark RAG pipelines");
    expect(push).not.toHaveBeenCalled();
    expect(replace).not.toHaveBeenCalled();
    expect(assign).not.toHaveBeenCalled();
  });

  it("gives the figures with their source, and says when the rules do worse", async () => {
    renderWithClient(<Home />);
    expect(await screen.findByText("Configurations tested")).toBeVisible();
    expect(screen.getByText("24")).toBeInTheDocument();
    expect(screen.getByText("41")).toBeInTheDocument();
    expect(screen.getByText("0.813")).toBeInTheDocument();
    expect(
      screen.getByText(
        "Run on 4 Mar 2026 with the offline hash embedder and a stub LLM. Questions were written by an agent, not by people. Same corpus as the rules were tuned on.",
      ),
    ).toBeInTheDocument();
    expect(
      await screen.findByText(
        /does worse than the fixed default: its mean regret is 0\.210 against 0\.070/,
      ),
    ).toBeInTheDocument();
  });

  it("leaves a tile and the regret line out when there is nothing to show", async () => {
    answers["/api/v1/bench/summary"] = () => json({ ...summary, best: null });
    answers["/api/v1/bench/report"] = () => failure(500, "INTERNAL", "Broken");
    renderWithClient(<Home />);
    expect(await screen.findByText("Golden questions")).toBeInTheDocument();
    expect(screen.queryByText("Best MRR@10")).toBeNull();
    expect(screen.queryByText(/regret/)).toBeNull();
  });

  it("says that no benchmark is committed", async () => {
    answers["/api/v1/bench/summary"] = () =>
      failure(404, "NOT_FOUND", "No benchmark has been committed yet");
    renderWithClient(<Home />);
    expect(
      await screen.findByText("No benchmark has been committed yet."),
    ).toBeInTheDocument();
  });

  it("shows no number at all when the queries fail", async () => {
    answers["/api/v1/bench/summary"] = answers["/api/v1/bench/report"] = () =>
      failure(500, "INTERNAL", "Broken");
    const { container } = renderWithClient(<Home />);
    expect(
      await screen.findByText("The benchmark results could not be loaded."),
    ).toBeInTheDocument();
    await screen.findByRole("link", { name: "Sign in" });
    expect(container.textContent).not.toMatch(/\d/);
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "How it works" })).toBeVisible();
  });

  describe("signed in", () => {
    beforeEach(() => {
      answers["/api/v1/auth/me"] = () => json(user);
    });

    const pick = async () => {
      renderWithClient(<Home />);
      const actor = userEvent.setup();
      await screen.findByRole("button", { name: "Analyse a file" });
      const input = screen.getByLabelText<HTMLInputElement>("File to analyse");
      expect(input.accept).toBe(".pdf,.txt,.md");
      return { actor, input };
    };

    it("analyses a picked file and shows its report", async () => {
      const { actor, input } = await pick();
      expect(
        screen.getByRole("link", { name: "Open dashboard" }),
      ).toHaveAttribute("href", "/dashboard");
      await actor.upload(input, new File(["x"], "a.txt"));
      await waitFor(() => expect(FakeXhr.all).toHaveLength(1));
      expect(FakeXhr.all[0].url).toBe(
        "/api/v1/analyze?priority=accuracy&budget=moderate",
      );
      await act(async () => FakeXhr.all[0].answer(200, fileAnalysis()));
      expect(await screen.findByRole("dialog")).toHaveTextContent(
        "Analysis of a.txt",
      );
      // The same file again is analysed again.
      await actor.click(screen.getByRole("button", { name: "Dismiss" }));
      await actor.upload(input, new File(["x"], "a.txt"));
      await waitFor(() => expect(FakeXhr.all).toHaveLength(2));
    });

    it("says why a scan failed and returns the button to rest", async () => {
      const { actor, input } = await pick();
      await actor.upload(input, new File(["x"], "a.txt"));
      await waitFor(() => expect(FakeXhr.all).toHaveLength(1));
      const button = screen.getByRole("button", { name: "Analyse a file" });
      expect(button).toHaveAttribute("aria-busy", "true");
      await act(async () =>
        FakeXhr.all[0].answer(422, {
          error: { code: "VALIDATION_ERROR", message: "No text" },
        }),
      );
      expect(button).not.toHaveAttribute("aria-busy", "true");
    });

    it("keeps a refusal on the page, with no retry at a limit", async () => {
      const { actor, input } = await pick();
      await actor.upload(input, new File(["x"], "a.txt"));
      await waitFor(() => expect(FakeXhr.all).toHaveLength(1));
      await act(async () =>
        FakeXhr.all[0].answer(422, {
          error: {
            code: "VALIDATION_ERROR",
            message: "The text is too long to analyse",
            details: { reason: "analysis_limit" },
          },
        }),
      );
      expect(screen.getByRole("alert")).toHaveTextContent(
        "The text is too long to analyse",
      );
      expect(
        screen.queryByRole("button", { name: "Analyse again" }),
      ).toBeNull();
    });

    it("says that an analysis was cancelled", async () => {
      const { actor, input } = await pick();
      await actor.upload(input, new File(["x"], "a.txt"));
      await waitFor(() => expect(FakeXhr.all).toHaveLength(1));
      act(() => FakeXhr.all[0].progress(100));
      expect(
        screen.getByText(/This can take several minutes/),
      ).toBeInTheDocument();
      await actor.click(
        screen.getByRole("button", { name: "Cancel analysis" }),
      );
      expect(
        screen.getByText("The analysis was cancelled."),
      ).toBeInTheDocument();
      await actor.click(screen.getByRole("button", { name: "Analyse again" }));
      await waitFor(() => expect(FakeXhr.all).toHaveLength(2));
    });

    it("says in the report why the file was not uploaded", async () => {
      const { actor, input } = await pick();
      await actor.upload(input, new File(["x"], "a.txt"));
      await waitFor(() => expect(FakeXhr.all).toHaveLength(1));
      await act(async () => FakeXhr.all[0].answer(200, fileAnalysis()));
      await actor.click(
        await screen.findByRole("button", {
          name: "Continue to the visualizer",
        }),
      );
      await waitFor(() => expect(FakeXhr.all).toHaveLength(2));
      await act(async () =>
        FakeXhr.all[1].answer(413, {
          error: {
            code: "BAD_REQUEST",
            message: "Your limit of 5 documents is reached",
            details: { reason: "quota_exceeded" },
          },
        }),
      );
      expect(
        within(screen.getByRole("dialog")).getByRole("alert"),
      ).toHaveTextContent("Your limit of 5 documents is reached");
    });
  });
});
