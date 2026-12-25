import { CalibrationBlock } from "@/components/bench/calibration-table";
import { Provenance } from "@/components/bench/provenance";
import { Table, Td, Th } from "@/components/ui/table";
import type { BenchCalibration, BenchHoldoutComparison } from "@/lib/api/types";
import { displayLabel, fixed3, signed3 } from "@/lib/bench";

export const NO_HOLDOUT =
  "No held-out result has been committed. Everything on this page is in-sample: the rules and these results share one corpus.";
const UNREADABLE =
  "The held-out result could not be read. The recommender is not shown to beat the fixed default.";

type Difference = BenchHoldoutComparison["differences"][number];
type ArmKey = BenchHoldoutComparison["arms"][number]["key"];

function armName(key: ArmKey, comparison: BenchHoldoutComparison): string {
  return {
    r4: `Recommender (rules revision ${comparison.rules_revision})`,
    r3: `Previous rules (revision ${comparison.previous_rules_revision})`,
    default: "Fixed default (recursive 512/50, hybrid, no reranker)",
    random: "Random grid cell (expected)",
  }[key];
}

function range(interval: number[] | null): string {
  return interval
    ? `${signed3(interval[0])} to ${signed3(interval[1])}`
    : "Not available";
}

const VERDICTS: Record<string, string> = {
  higher: "Recommender higher",
  lower: "Recommender lower",
  not_distinguished: "Not distinguished",
};

/** The test's finding against one arm, in words chosen by its verdict. */
function finding(difference: Difference, subject: string): string {
  const figures = `${signed3(difference.mean)} mean MRR@10, 95% interval ${range(difference.interval_groups)}`;
  if (difference.verdict === "higher") {
    return `The recommender was higher than ${subject} (${figures}).`;
  }
  if (difference.verdict === "lower") {
    return `The recommender was lower than ${subject} (${figures}).`;
  }
  return `The recommender is not shown to beat ${subject} (${figures}).`;
}

const SUBJECTS = {
  default: "the fixed default",
  random: "a random configuration",
  r3: "the previous rules",
};
const ORDER = ["default", "random", "r3"] as const;

function Lead({ comparison }: { comparison: BenchHoldoutComparison }) {
  const differences = ORDER.flatMap((against) =>
    comparison.differences.filter((d) => d.against === against),
  );
  const tooFew = differences.some((d) => d.too_few_groups);
  return (
    <div className="flex max-w-prose flex-col gap-2">
      {differences.map((difference) => (
        <p
          key={difference.against}
          className={
            difference.against === "default" ? "text-base font-semibold" : ""
          }
        >
          {finding(difference, SUBJECTS[difference.against])}
        </p>
      ))}
      <p>
        In {comparison.groups_recommending_default} of {comparison.group_count}{" "}
        groups the rules recommend the fixed default itself, so there this test
        cannot separate the two.
        {tooFew
          ? ` ${comparison.group_count} groups are too few for a reliable interval.`
          : ""}
      </p>
      <p className="text-muted">
        The rules (commit{" "}
        <span className="font-mono">{comparison.rules_commit}</span>) were fixed
        before this set was opened, and it was run once. Its documents and
        questions were written by an AI agent, not by users. No language model
        or cross-encoder was measured.
        {comparison.excluded > 0
          ? ` ${comparison.excluded} questions were left out.`
          : ""}
      </p>
    </div>
  );
}

/**
 * The held-out test, apart from everything in-sample. Its leading figures and verdict come from
 * the committed comparison; its calibration documents give the detail.
 */
export function HoldoutPanel({
  calibrations,
  comparison,
  unreadable,
}: {
  calibrations: BenchCalibration[];
  comparison: BenchHoldoutComparison | null;
  /** The committed files the server could not read. */
  unreadable: string[];
}) {
  const damaged = unreadable.some((name) => name.startsWith("heldout"));
  const current = Math.max(0, ...calibrations.map((c) => c.rules_revision));
  const source =
    calibrations.find((c) => c.rules_revision === comparison?.rules_revision) ??
    calibrations[0];
  const provenance = source && {
    ...source,
    source: comparison?.source ?? source.source,
  };
  return (
    <section aria-labelledby="holdout-title" className="flex flex-col gap-4">
      <h2 id="holdout-title" className="text-base font-semibold">
        Held-out test of the recommender
      </h2>
      {damaged ? (
        // With the comparison read, its verdicts lead below.
        <p className={comparison ? "" : "max-w-prose text-base font-semibold"}>
          {comparison
            ? "Part of the held-out result could not be read."
            : UNREADABLE}
        </p>
      ) : (
        calibrations.length === 0 &&
        !comparison && <p className="max-w-prose">{NO_HOLDOUT}</p>
      )}
      {comparison && (
        <>
          <Lead comparison={comparison} />
          {provenance && <Provenance of={provenance} />}
          <Table aria-label={`Held-out arms, ${comparison.embedding_model}`}>
            <thead>
              <tr>
                <Th>Choice</Th>
                <Th numeric>Mean MRR@10</Th>
                <Th numeric>Mean regret</Th>
              </tr>
            </thead>
            <tbody>
              {(["r4", "default", "random", "r3"] as const).flatMap((key) =>
                comparison.arms
                  .filter((arm) => arm.key === key)
                  .map((arm) => (
                    <tr key={key}>
                      <Td className="min-w-52">{armName(key, comparison)}</Td>
                      <Td numeric>{fixed3(arm.mean_mrr)}</Td>
                      <Td numeric>{fixed3(arm.mean_regret)}</Td>
                    </tr>
                  )),
              )}
            </tbody>
          </Table>
          {provenance && <Provenance of={provenance} />}
          <Table
            aria-label={`Held-out differences, ${comparison.embedding_model}`}
          >
            <thead>
              <tr>
                <Th>Recommender minus</Th>
                <Th numeric>Difference in MRR@10</Th>
                <Th numeric>95% interval over groups</Th>
                <Th numeric>Won / tied / lost</Th>
                <Th>Verdict</Th>
              </tr>
            </thead>
            <tbody>
              {ORDER.flatMap((against) =>
                comparison.differences
                  .filter((d) => d.against === against)
                  .map((d) => (
                    <tr key={against}>
                      <Td className="min-w-52">
                        {armName(against, comparison)}
                      </Td>
                      <Td numeric>{signed3(d.mean)}</Td>
                      <Td numeric>{range(d.interval_groups)}</Td>
                      <Td numeric>
                        {d.won} / {d.tied} / {d.lost}
                      </Td>
                      <Td className="whitespace-nowrap">
                        {VERDICTS[d.verdict] ?? d.verdict}
                      </Td>
                    </tr>
                  )),
              )}
            </tbody>
          </Table>
          {provenance && <Provenance of={provenance} />}
          <Table aria-label={`Held-out groups, ${comparison.embedding_model}`}>
            <thead>
              <tr>
                <Th>Group</Th>
                <Th>Recommended</Th>
                <Th numeric>Recommender</Th>
                <Th numeric>Fixed default</Th>
                <Th numeric>Random cell</Th>
                <Th numeric>Previous rules</Th>
                <Th numeric>Best MRR@10</Th>
              </tr>
            </thead>
            <tbody>
              {comparison.groups.map((g) => (
                <tr key={g.group}>
                  <Td>
                    {g.group}
                    <span className="block text-xs whitespace-nowrap text-muted">
                      {g.questions} questions
                    </span>
                  </Td>
                  <Td className="min-w-48 font-mono text-xs">
                    {g.recommended
                      ? displayLabel(g.recommended)
                      : "Not measured"}
                  </Td>
                  {[g.r4, g.default, g.random, g.r3, g.best].map(
                    (value, index) => (
                      <Td key={index} numeric>
                        {value === null ? "Not measured" : fixed3(value)}
                      </Td>
                    ),
                  )}
                </tr>
              ))}
            </tbody>
          </Table>
        </>
      )}
      {calibrations.map((calibration) => (
        <CalibrationBlock
          key={calibration.source}
          calibration={calibration}
          earlier={calibration.rules_revision < current}
        />
      ))}
    </section>
  );
}
