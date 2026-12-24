import { Provenance } from "@/components/bench/provenance";
import { Badge } from "@/components/ui/badge";
import { Table, Td, Th } from "@/components/ui/table";
import type { BenchContextual, BenchParity } from "@/lib/api/types";
import { displayLabel, fixed3 } from "@/lib/bench";
import { formatPercent } from "@/lib/format";

function context(sources: Record<string, number>): string {
  const names = Object.keys(sources);
  return names.length === 1 && names[0] === "deterministic"
    ? "The context is the document's title and heading path, not text written by a language model."
    : `Context by source: ${Object.entries(sources)
        .map(([name, count]) => `${name} ${count}`)
        .join(", ")}.`;
}

/** Positive is fewer failures with context. */
function reduction(value: number | null): string {
  return value === null ? "Not available" : formatPercent(value);
}

/** Plain chunks against contextual ones, for one embedder. */
export function ContextualTable({ result }: { result: BenchContextual }) {
  const weak = result.arms.filter((arm) => arm.too_few_misses).length;
  const pair = (plain: string, contextual: string) =>
    `${plain} → ${contextual}`;
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <h3 className="font-mono font-semibold break-words">{result.embedder}</h3>
      <Provenance of={result} />
      <p className="max-w-prose">
        {context(result.context_sources)}{" "}
        {weak > 0 &&
          `${
            weak === result.arms.length
              ? "No arm here can tell whether context helps"
              : `${weak} of ${result.arms.length} arms cannot tell`
          }: without context they miss fewer than ${result.min_missed_items} questions at 20. `}
        No significance test was run.
      </p>
      <Table aria-label={`Contextual chunking, ${result.embedder}`}>
        <thead>
          <tr>
            <Th>Retriever and reranker</Th>
            <Th numeric>Failure@20, plain → context</Th>
            <Th numeric>Relative reduction</Th>
            <Th numeric>Missed@20</Th>
            <Th numeric>recall@5</Th>
            <Th numeric>MRR@10</Th>
          </tr>
        </thead>
        <tbody>
          {result.arms.map(({ baseline, contextual, ...arm }) => (
            <tr key={`${arm.retriever}/${arm.reranker}`}>
              <Td className="min-w-48">
                <span className="font-mono text-xs">
                  {arm.retriever} · {displayLabel(arm.reranker)}
                </span>{" "}
                {arm.too_few_misses && (
                  <Badge tone="warn">too few misses to tell</Badge>
                )}
              </Td>
              <Td numeric>
                {pair(
                  formatPercent(baseline.failure_rate_at_20),
                  formatPercent(contextual.failure_rate_at_20),
                )}
              </Td>
              <Td numeric>{reduction(arm.relative_reduction)}</Td>
              <Td numeric>
                {pair(
                  baseline.missed_items_at_20.toFixed(1),
                  contextual.missed_items_at_20.toFixed(1),
                )}
              </Td>
              <Td numeric>
                {pair(
                  fixed3(baseline.recall_at_5),
                  fixed3(contextual.recall_at_5),
                )}
              </Td>
              <Td numeric>
                {pair(fixed3(baseline.mrr_at_10), fixed3(contextual.mrr_at_10))}
              </Td>
            </tr>
          ))}
        </tbody>
      </Table>
    </div>
  );
}

/** The benchmark searches in memory, the product in Postgres: what that changes. */
export function ParityTable({ result }: { result: BenchParity }) {
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <h3 className="font-mono font-semibold break-words">{result.embedder}</h3>
      <Provenance of={result} />
      <p className="text-xs text-muted">
        {result.questions} questions over {result.chunks} chunks, top{" "}
        {result.top_k}, hybrid alpha {result.alpha}.
      </p>
      <Table aria-label={`Backend parity, ${result.embedder}`}>
        <thead>
          <tr>
            <Th>Retriever</Th>
            <Th>Backend</Th>
            <Th numeric>MRR@10</Th>
            <Th numeric>recall@10</Th>
            <Th numeric>hit@10</Th>
          </tr>
        </thead>
        <tbody>
          {result.rows.map((row) => (
            <tr key={`${row.retriever}/${row.backend}`}>
              <Td>{row.retriever}</Td>
              <Td>{row.backend}</Td>
              <Td numeric>{fixed3(row.mrr_at_10)}</Td>
              <Td numeric>{fixed3(row.recall_at_10)}</Td>
              <Td numeric>{fixed3(row.hit_at_10)}</Td>
            </tr>
          ))}
        </tbody>
      </Table>
    </div>
  );
}
