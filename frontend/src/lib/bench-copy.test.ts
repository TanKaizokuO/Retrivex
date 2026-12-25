// covers: F-UI-04
import { describe, expect, it } from "vitest";

import type { BenchChoice } from "@/lib/api/types";
import {
  notShownHeldOut,
  provenance,
  quotedCalibration,
  regretSentence,
} from "@/lib/bench-copy";
import { BGE_CALIBRATION } from "@/test/fixtures/bench";

const environment = {
  generated_at: "2026-03-04T23:30:00+00:00",
  embedding_providers: { "retrivex-hash-384": "retrivex" },
  llm_provider: "fake",
  label_source: "agent-curated (not human labels)",
  in_sample: true,
};

describe("provenance", () => {
  it("names the offline embedder, the stub and who wrote the questions", () => {
    expect(provenance(environment)).toBe(
      "Run on 4 Mar 2026 with the offline hash embedder and a stub LLM. Questions were written by an agent, not by people. Same corpus as the rules were tuned on.",
    );
  });

  it("names a real embedder and leaves out what is not recorded", () => {
    expect(
      provenance({
        embedding_providers: { "BAAI/bge": "local" },
        llm_provider: null,
        label_source: "written by two people",
        in_sample: false,
      }),
    ).toBe("With the BAAI/bge embedder. Labels: written by two people.");
    expect(provenance({})).toBe("");
  });
});

const choices = (recommended: number, fallback: number): BenchChoice[] =>
  [
    ["recommended", recommended],
    ["default", fallback],
  ].map(([key, mean_regret]) => ({
    key: key as BenchChoice["key"],
    groups: 4,
    top1: 0,
    top3: 0,
    mean_regret: mean_regret as number,
    max_regret: 0.2,
  }));
const hash = { model: "retrivex-hash-384", provider: "retrivex" };
const real = { model: "BAAI/bge", provider: "local" };

describe("regretSentence", () => {
  it("says when the recommender does worse than the default", () => {
    expect(regretSentence(choices(0.115, 0.044), real)).toBe(
      "In-sample, with BAAI/bge, the recommender does worse than the fixed default: its mean regret is 0.115 against 0.044 (lower is better).",
    );
  });

  it("counts a difference within 0.01 as no different", () => {
    for (const recommended of [0.054, 0.034]) {
      expect(regretSentence(choices(recommended, 0.044), hash)).toContain(
        "with the offline hash embedder (retrivex-hash-384), the recommender does no different from the fixed default",
      );
    }
  });

  it("never says that a lower in-sample regret beats the default", () => {
    const sentence = regretSentence(choices(0.029, 0.044), real, true)!;
    expect(sentence).toBe(
      "An in-sample figure does not show that the recommender beats the fixed default. In-sample, with BAAI/bge, its mean regret is 0.029 and the default's is 0.044 (lower is better). On held-out documents it was not shown to beat the fixed default.",
    );
    expect(sentence).not.toMatch(/better than|outperform|improve/);
  });

  it("says nothing without both figures", () => {
    expect(regretSentence(choices(Number.NaN, 0.044), real)).toBeNull();
    expect(regretSentence(choices(0.1, 0.044).slice(0, 1), real)).toBeNull();
  });
});

describe("quotedCalibration", () => {
  const entry = (embedding_provider: string, rules_revision: number) => ({
    ...BGE_CALIBRATION,
    embedding_provider,
    rules_revision,
  });

  it("takes the newest rules of a real embedder, else of the hash one", () => {
    const real2 = entry("local", 2);
    const real3 = entry("local", 3);
    const hash4 = entry("retrivex", 4);
    expect(quotedCalibration([hash4, real2, real3])).toBe(real3);
    expect(quotedCalibration([entry("retrivex", 2), hash4])).toBe(hash4);
    expect(quotedCalibration([])).toBeNull();
    expect(quotedCalibration([{ ...real3, in_sample: false }])).toBeNull();
  });

  it("matches the held-out test by embedder and rules", () => {
    const calibration = entry("local", 3);
    const comparison = (verdict: string, revision = 3) =>
      ({
        embedding_model: calibration.embedder,
        rules_revision: revision,
        differences: [{ against: "default", verdict }],
      }) as never;
    expect(notShownHeldOut(comparison("none"), calibration)).toBe(true);
    expect(notShownHeldOut(comparison("higher"), calibration)).toBe(false);
    expect(notShownHeldOut(comparison("none", 2), calibration)).toBe(false);
    expect(notShownHeldOut(null, calibration)).toBe(false);
  });
});
