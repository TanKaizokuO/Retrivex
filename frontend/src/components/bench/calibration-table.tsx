import { Provenance } from "@/components/bench/provenance";
import { Badge } from "@/components/ui/badge";
import { Table, Td, Th } from "@/components/ui/table";
import type {
  BenchCalibration,
  BenchChoice,
  BenchGroupResult,
} from "@/lib/api/types";
import { displayLabel, fixed3 } from "@/lib/bench";

export const CHOICES: Record<BenchChoice["key"], string> = {
  recommended: "Recommender, as recommended",
  nearest: "Nearest grid cell",
  random: "Random cell (expected)",
  default: "Fixed default",
};

/** A count of groups; a random cell's is an expectation, so it has decimals. */
function count(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(2);
}

function Result({
  result,
  config,
}: {
  result: BenchGroupResult | null;
  config?: string | null;
}) {
  return (
    <Td className="min-w-36 align-top">
      {result ? (
        <>
          <span className="font-mono tabular-nums">{fixed3(result.mrr)}</span>
          <span className="block text-xs text-muted">
            regret {fixed3(result.regret)}, rank {result.rank} of {result.cells}
          </span>
        </>
      ) : (
        "Not measured"
      )}
      {config && (
        <span className="block font-mono text-xs break-words text-muted">
          {displayLabel(config)}
        </span>
      )}
    </Td>
  );
}

/** One calibration: the four ways of choosing, then the groups they are averaged over. */
export function CalibrationBlock({
  calibration,
  sentence,
  earlier = false,
}: {
  calibration: BenchCalibration;
  /** What the figures say, in words; see `calibrationSentence`. */
  sentence?: string | null;
  /** These rules have been replaced since. */
  earlier?: boolean;
}) {
  const { embedder, rules_revision: revision, choices, groups } = calibration;
  const sample = calibration.in_sample === false ? "held-out" : "in-sample";
  const name = `${embedder}, rules revision ${revision}, ${sample}`;
  const groupCount = groups.length;
  return (
    <article aria-label={name} className="flex min-w-0 flex-col gap-2">
      <h3 className="font-semibold break-words">
        <span className="font-mono">{embedder}</span>, rules revision {revision}{" "}
        {earlier && <Badge tone="neutral">Earlier rules</Badge>}
      </h3>
      <Provenance of={calibration} />
      {sentence && <p className="max-w-prose">{sentence}</p>}
      <Table aria-label={`Four ways of choosing: ${name}`}>
        <thead>
          <tr>
            <Th>Choice</Th>
            <Th numeric>Mean regret</Th>
            <Th numeric>Max regret</Th>
            <Th numeric>Top-1 of {groupCount}</Th>
            <Th numeric>Top-3 of {groupCount}</Th>
          </tr>
        </thead>
        <tbody>
          {choices.map((choice) => (
            <tr key={choice.key}>
              <Td className="min-w-44">{CHOICES[choice.key]}</Td>
              <Td numeric>{fixed3(choice.mean_regret)}</Td>
              <Td numeric>
                {choice.max_regret === null
                  ? "Not available"
                  : fixed3(choice.max_regret)}
              </Td>
              <Td numeric>{count(choice.top1)}</Td>
              <Td numeric>{count(choice.top3)}</Td>
            </tr>
          ))}
        </tbody>
      </Table>
      <p className="text-xs text-muted">
        Per group: {embedder}, rules revision {revision}, {sample}. MRR@10, with
        the regret and rank below it. The grid has {calibration.cells} cells
        {calibration.excluded_rerankers.length > 0
          ? `; it leaves out ${calibration.excluded_rerankers.map(displayLabel).join(", ")}, scored by the stub LLM`
          : ""}
        . A recommendation outside the grid is ranked beside it, so it can be
        out of one more, and above the best grid score.
      </p>
      <Table aria-label={`Groups: ${name}`}>
        <thead>
          <tr>
            <Th>Group</Th>
            <Th>Recommender</Th>
            <Th>Nearest grid cell</Th>
            <Th>Fixed default</Th>
            <Th numeric>Best grid MRR@10</Th>
          </tr>
        </thead>
        <tbody>
          {groups.map((group) => (
            <tr key={group.group}>
              <Td className="align-top">
                {group.group}
                <span className="block text-xs whitespace-nowrap text-muted">
                  {group.answerable} questions
                </span>
              </Td>
              <Result
                result={group.recommended}
                config={group.recommended_label}
              />
              <Result
                result={group.nearest}
                config={group.nearest_exact ? null : group.nearest_label}
              />
              <Result result={group.default} />
              <Td numeric className="align-top">
                {group.nearest
                  ? fixed3(group.nearest.best_mrr)
                  : "Not measured"}
              </Td>
            </tr>
          ))}
        </tbody>
      </Table>
    </article>
  );
}
