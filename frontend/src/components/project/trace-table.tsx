import { ProviderBadge } from "@/components/provider-badge";
import { StatusBadge } from "@/components/status-badge";
import { Table, Td, Th } from "@/components/ui/table";
import type { QueryTrace } from "@/lib/api/types";
import { formatMs, formatUsd } from "@/lib/format";

/** A step the server computes itself: "retrivex" without a model is not the offline embedder. */
const builtIn = (stage: QueryTrace["stages"][number]) =>
  stage.provider === "retrivex" && !stage.model;

/**
 * What each stage of a run took: time, who computed it, tokens, cost and how it ended. An unknown
 * cost is "Not available", never zero. Tied to no page.
 */
export function TraceTable({
  trace,
  label = "Stages of the query",
}: {
  trace: QueryTrace;
  label?: string;
}) {
  return (
    <Table aria-label={label}>
      <thead>
        <tr>
          <Th>Stage</Th>
          <Th numeric>Time</Th>
          <Th>Provider</Th>
          <Th numeric>Tokens</Th>
          <Th numeric>Cost</Th>
          <Th>Status</Th>
        </tr>
      </thead>
      <tbody>
        {trace.stages.map((stage, index) => (
          <tr key={index}>
            <Td className="whitespace-nowrap">{stage.name}</Td>
            <Td numeric>{formatMs(stage.ms)}</Td>
            <Td className="whitespace-nowrap">
              {builtIn(stage) ? (
                <span className="text-muted">Built in</span>
              ) : stage.provider ? (
                <ProviderBadge provider={stage.provider} />
              ) : (
                <span className="text-muted">None</span>
              )}
              {stage.model ? (
                <span className="ml-2 font-mono text-xs text-muted">
                  {stage.model}
                </span>
              ) : null}
            </Td>
            <Td numeric>{stage.tokens.toLocaleString("en-US")}</Td>
            <Td numeric>{formatUsd(stage.cost_usd)}</Td>
            <Td>
              <StatusBadge status={stage.status} />
            </Td>
          </tr>
        ))}
        <tr className="font-medium">
          <Td>Total</Td>
          <Td numeric>{formatMs(trace.total_ms)}</Td>
          <Td />
          <Td numeric>{trace.tokens.toLocaleString("en-US")}</Td>
          <Td numeric>{formatUsd(trace.cost_usd)}</Td>
          <Td />
        </tr>
      </tbody>
    </Table>
  );
}
