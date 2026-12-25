/** The landing page's sentences about the committed benchmark. Pure: no figure is written here. */
import type {
  BenchCalibration,
  BenchChoice,
  BenchHoldoutComparison,
} from "@/lib/api/types";
import { againstText, embedderName, fixed3 } from "@/lib/bench";

const day = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
  timeZone: "UTC",
});

/** "23 Dec 2026", or null. */
export function runDate(iso: unknown): string | null {
  const at = typeof iso === "string" ? Date.parse(iso) : Number.NaN;
  return Number.isNaN(at) ? null : day.format(at);
}

const text = (value: unknown): string | null =>
  typeof value === "string" && value !== "" ? value : null;

/**
 * When, with what and on whose questions the figures were measured, from a result's
 * `environment`. What it does not record is not said.
 */
export function provenance(environment: Record<string, unknown>): string {
  const sentences: string[] = [];

  const date = runDate(environment.generated_at);
  const providers = Object.entries(
    (environment.embedding_providers ?? {}) as Record<string, unknown>,
  );
  const used = providers.map(([model, provider]) =>
    provider === "retrivex"
      ? "the offline hash embedder"
      : `the ${model} embedder`,
  );
  const llm = text(environment.llm_provider);
  if (llm === "fake") used.push("a stub LLM");
  else if (llm) used.push(`the ${llm} language model`);
  const run = [
    date ? `Run on ${date}` : null,
    used.length ? `with ${used.join(" and ")}` : null,
  ].filter(Boolean);
  if (run.length) {
    const line = run.join(" ");
    sentences.push(`${line.charAt(0).toUpperCase()}${line.slice(1)}.`);
  }

  const labels = text(environment.label_source);
  if (labels?.startsWith("agent")) {
    sentences.push("Questions were written by an agent, not by people.");
  } else if (labels) {
    sentences.push(`Labels: ${labels}.`);
  }
  if (environment.in_sample === true) {
    sentences.push("Same corpus as the rules were tuned on.");
  }
  return sentences.join(" ");
}

/**
 * The calibration the landing page quotes: a real embedder before the offline hash one, and of
 * that embedder's entries the newest rules. Only in-sample entries.
 */
export function quotedCalibration(
  calibrations: readonly BenchCalibration[],
): BenchCalibration | null {
  const inSample = calibrations.filter((c) => c.in_sample !== false);
  const real = inSample.filter(
    (c) => !["retrivex", "fake"].includes(c.embedding_provider),
  );
  const newest = [...(real.length ? real : inSample)].sort(
    (a, b) => b.rules_revision - a.rules_revision,
  );
  return newest[0] ?? null;
}

/** Whether the held-out test of these rules and embedder did not show a gain over the default. */
export function notShownHeldOut(
  comparison: BenchHoldoutComparison | null | undefined,
  calibration: BenchCalibration,
): boolean {
  if (
    !comparison ||
    comparison.embedding_model !== calibration.embedder ||
    comparison.rules_revision !== calibration.rules_revision
  ) {
    return false;
  }
  const test = comparison.differences.find((d) => d.against === "default");
  return Boolean(test && test.verdict !== "higher");
}

/**
 * The recommender's mean regret beside the fixed default's, in words built from the figures.
 *
 * These are in-sample figures (the rules were tuned on the corpus), so a lower regret is never
 * worded as the recommender doing better. Null when either figure is missing.
 */
export function regretSentence(
  choices: readonly BenchChoice[],
  embedder: { model: string; provider: string | null },
  heldOutNotShown = false,
): string | null {
  const regret = (key: BenchChoice["key"]) =>
    choices.find((choice) => choice.key === key)?.mean_regret;
  const recommended = regret("recommended");
  const fallback = regret("default");
  if (!Number.isFinite(recommended) || !Number.isFinite(fallback)) return null;
  const name = embedderName(embedder.model, embedder.provider);
  const [mine, theirs] = [fixed3(recommended!), fixed3(fallback!)];
  const against = againstText(recommended!, fallback!);

  const sentences =
    against === "better than"
      ? [
          "An in-sample figure does not show that the recommender beats the fixed default.",
          `In-sample, with ${name}, its mean regret is ${mine} and the default's is ${theirs} (lower is better).`,
        ]
      : [
          `In-sample, with ${name}, the recommender does ${against} the fixed default: its mean regret is ${mine} against ${theirs} (lower is better).`,
        ];
  if (heldOutNotShown) {
    sentences.push(
      "On held-out documents it was not shown to beat the fixed default.",
    );
  }
  return sentences.join(" ");
}
