/** Ordering, comparisons and wording for benchmark results. Pure: no figure is written here. */
import type {
  BenchCalibration,
  BenchCell,
  BenchHoldoutComparison,
} from "@/lib/api/types";

export const MRR = "mrr@10";
/** Two mean regrets this close read "no different from". */
export const SAME_MARGIN = 0.01;

type Value = number | null;

/**
 * A configuration label as it is shown. FlashRank is not installed: this build runs BM25 under its
 * name (`rerank/registry.py`), and the committed labels keep the name.
 */
export function displayLabel(label: string): string {
  return label.replace(
    /\bflashrank\b(?! \(BM25)/g,
    "flashrank (BM25 in this build)",
  );
}

export function metric(cell: BenchCell, name: string): Value {
  return cell.status === "ok" ? (cell.metrics[name] ?? null) : null;
}

export function p50(cell: BenchCell): Value {
  return cell.status === "ok" ? (cell.latency_ms.p50 ?? null) : null;
}

/** Null is an unpriced cell: it is never read as free. */
export function costPerQuery(cell: BenchCell): Value {
  return cell.status === "ok" ? (cell.cost.per_query_usd ?? null) : null;
}

/** By code units, so the order does not depend on the reader's locale. */
function compare(a: string | number, b: string | number): number {
  if (a < b) return -1;
  return a > b ? 1 : 0;
}

export type SortKey = "label" | "mrr" | "hit5" | "ndcg" | "p50" | "cost";
export type SortDirection = "ascending" | "descending";

const SORT_VALUES: Record<
  SortKey,
  (cell: BenchCell) => string | number | null
> = {
  label: (cell) => cell.label,
  mrr: (cell) => metric(cell, MRR),
  hit5: (cell) => metric(cell, "hit@5"),
  ndcg: (cell) => metric(cell, "ndcg@10"),
  p50,
  cost: costPerQuery,
};

/**
 * A sorted copy. Unknown values are last in both directions, failed cells after those, and equal
 * values are ordered by id, so the order never depends on the order given.
 */
export function sortCells(
  cells: readonly BenchCell[],
  key: SortKey,
  direction: SortDirection,
): BenchCell[] {
  const value = SORT_VALUES[key];
  const sign = direction === "ascending" ? 1 : -1;
  return [...cells].sort((a, b) => {
    const failed = Number(a.status !== "ok") - Number(b.status !== "ok");
    if (failed) return failed;
    if (a.status === "ok") {
      const left = value(a);
      const right = value(b);
      if (left === null || right === null) {
        const unknown = Number(left === null) - Number(right === null);
        if (unknown) return unknown;
      } else {
        const order = compare(left, right);
        if (order) return order * sign;
      }
    }
    return compare(a.id, b.id);
  });
}

/**
 * The cells not dominated on MRR@10 (higher is better) and cost per query (lower is better), in
 * order of cost. A cell is dominated when another has MRR at least as high and cost at most as
 * high, one of them strictly; exact ties are all kept. A cell without either figure is left out.
 */
export function paretoFront(cells: readonly BenchCell[]): BenchCell[] {
  const points = cells.flatMap((cell) => {
    const mrr = metric(cell, MRR);
    const cost = costPerQuery(cell);
    return mrr === null || cost === null ? [] : [{ cell, mrr, cost }];
  });
  return points
    .filter(
      (point) =>
        !points.some(
          (other) =>
            other.mrr >= point.mrr &&
            other.cost <= point.cost &&
            (other.mrr > point.mrr || other.cost < point.cost),
        ),
    )
    .sort(
      (a, b) =>
        a.cost - b.cost || b.mrr - a.mrr || compare(a.cell.id, b.cell.id),
    )
    .map((point) => point.cell);
}

/** The `n` successful cells with the highest MRR@10 (ties by nDCG@10, then id, as the report). */
export function topByMrr(cells: readonly BenchCell[], n: number): BenchCell[] {
  return cells
    .filter((cell) => metric(cell, MRR) !== null)
    .sort(
      (a, b) =>
        b.metrics[MRR] - a.metrics[MRR] ||
        (b.metrics["ndcg@10"] ?? 0) - (a.metrics["ndcg@10"] ?? 0) ||
        compare(a.id, b.id),
    )
    .slice(0, n);
}

export type Against = "better than" | "worse than" | "no different from";

/** How a mean regret stands against another. Lower regret is better. */
export function againstText(regret: number, other: number): Against {
  // The tolerance keeps a difference of exactly the margin on the "same" side.
  if (Math.abs(regret - other) <= SAME_MARGIN + 1e-9)
    return "no different from";
  return regret < other ? "better than" : "worse than";
}

export function fixed3(value: number): string {
  return value.toFixed(3);
}

/** "+0.085", "-0.019", "+0.000". */
export function signed3(value: number): string {
  const text = Math.abs(value).toFixed(3);
  return value < 0 && text !== "0.000" ? `−${text}` : `+${text}`;
}

export function embedderName(model: string, provider: string | null): string {
  return provider === "retrivex"
    ? `the offline hash embedder (${model})`
    : model;
}

/**
 * What a calibration's four choices say about the recommender, in words built from its figures.
 *
 * An in-sample result never says the recommender beats the fixed default: the rules and the result
 * share a corpus. It gives both figures, and what the held-out test found, when there is one.
 */
export function calibrationSentence(
  calibration: BenchCalibration,
  heldOut: BenchHoldoutComparison | null,
): string | null {
  const regret = (key: string) =>
    calibration.choices.find((choice) => choice.key === key)?.mean_regret;
  const recommended = regret("recommended");
  const random = regret("random");
  const fallback = regret("default");
  if (
    recommended === undefined ||
    random === undefined ||
    fallback === undefined
  ) {
    return null;
  }
  const name = embedderName(
    calibration.embedder,
    calibration.embedding_provider,
  );
  const versusRandom = againstText(recommended, random);
  const versusDefault = againstText(recommended, fallback);
  const start = `In-sample, with ${name}, the recommender does ${versusRandom} a random cell`;
  const parts: string[] = [];
  if (versusDefault === "better than") {
    parts.push(
      `${start}.`,
      `Its mean regret is ${fixed3(recommended)}, against ${fixed3(fallback)} for the fixed default. An in-sample figure does not show that it beats the default.`,
    );
  } else {
    const join =
      versusRandom === "better than" && versusDefault === "worse than"
        ? "but"
        : "and";
    parts.push(`${start} ${join} ${versusDefault} the fixed default.`);
  }
  if (heldOut) {
    if (heldOut.embedding_model !== calibration.embedder) {
      parts.push("No held-out test was run with this embedder.");
    } else if (heldOut.rules_revision === calibration.rules_revision) {
      const test = heldOut.differences.find((d) => d.against === "default");
      if (test && test.verdict !== "higher") {
        parts.push(
          "On held-out documents it was not shown to beat the fixed default.",
        );
      }
    }
  }
  return parts.join(" ");
}

/** Where the figures of a table or chart come from. */
export interface Source {
  source?: string;
  embedder: string;
  embedding_provider: string | null;
  llm_provider: string | null;
  label_source: string | null;
  generated_at: string | null;
  git_sha: string | null;
  in_sample?: boolean | null;
  golden_counts?: { curated: number; synthetic: number } | null;
}

type Json = Record<string, unknown>;

function isObject(value: unknown): value is Json {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function text(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function numbers(value: unknown): Record<string, number> {
  if (!isObject(value)) return {};
  return Object.fromEntries(
    Object.entries(value).filter(
      (entry): entry is [string, number] => typeof entry[1] === "number",
    ),
  );
}

/**
 * The cells and provenance of a run's `results.json`, which the contract leaves untyped. Null when
 * it has another shape.
 */
export function readRunResults(
  results: unknown,
): { provenance: Source; cells: BenchCell[] } | null {
  if (!isObject(results)) return null;
  const { environment: env, configs } = results;
  if (!isObject(env) || !Array.isArray(configs)) return null;
  if (!isObject(env.embedding_providers)) return null;
  const embedders = Object.entries(env.embedding_providers);
  if (embedders.length === 0 || !configs.every(isObject)) return null;
  const counts = isObject(env.golden_counts) ? env.golden_counts : null;
  return {
    provenance: {
      embedder: embedders.map(([model]) => model).join(", "),
      embedding_provider: text(embedders[0][1]),
      llm_provider: text(env.llm_provider),
      label_source: text(env.label_source),
      generated_at: text(env.generated_at),
      git_sha: text(env.git_sha),
      golden_counts:
        counts &&
        typeof counts.curated === "number" &&
        typeof counts.synthetic === "number"
          ? { curated: counts.curated, synthetic: counts.synthetic }
          : null,
    },
    cells: configs.map((config) => ({
      id: String(config.id),
      label: String(config.label),
      status: String(config.status),
      metrics: numbers(config.metrics),
      latency_ms: numbers(config.latency_ms),
      cost: isObject(config.cost)
        ? (config.cost as Record<string, number | null>)
        : {},
      stub_llm: config.stub_llm === true,
    })),
  };
}
