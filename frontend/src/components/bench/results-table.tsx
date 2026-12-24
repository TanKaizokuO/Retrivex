"use client";

import { useState } from "react";

import { StatusBadge } from "@/components/status-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Table, Td, Th } from "@/components/ui/table";
import type { BenchCell } from "@/lib/api/types";
import {
  costPerQuery,
  fixed3,
  metric,
  MRR,
  p50,
  sortCells,
  type SortDirection,
  type SortKey,
} from "@/lib/bench";
import { formatMs, formatUsd } from "@/lib/format";

const COLUMNS: { key: SortKey; label: string; first: SortDirection }[] = [
  { key: "label", label: "Configuration", first: "ascending" },
  { key: "mrr", label: "MRR@10", first: "descending" },
  { key: "hit5", label: "hit@5", first: "descending" },
  { key: "ndcg", label: "nDCG@10", first: "descending" },
  { key: "p50", label: "p50 latency", first: "ascending" },
  { key: "cost", label: "Cost per query", first: "ascending" },
];

const PAGE = 15;

/** A score reranker whose scores came from the stub model. */
export function isStub(label: string, llmProvider: string | null): boolean {
  return llmProvider === "fake" && label.includes("llm_");
}

function score(value: number | null): string {
  return value === null ? "Not available" : fixed3(value);
}

export function ResultsTable({
  cells,
  llmProvider,
  label,
}: {
  cells: BenchCell[];
  llmProvider: string | null;
  /** Names the table. */
  label: string;
}) {
  const [sort, setSort] = useState<{ key: SortKey; direction: SortDirection }>({
    key: "mrr",
    direction: "descending",
  });
  const [all, setAll] = useState(false);
  const sorted = sortCells(cells, sort.key, sort.direction);
  const failed = cells.filter((cell) => cell.status !== "ok").length;
  const shown = all ? sorted : sorted.slice(0, PAGE);

  const sortBy = (key: SortKey, first: SortDirection) =>
    setSort((current) =>
      current.key === key
        ? {
            key,
            direction:
              current.direction === "ascending" ? "descending" : "ascending",
          }
        : { key, direction: first },
    );

  return (
    <div className="flex min-w-0 flex-col gap-2">
      <Table aria-label={label}>
        <thead>
          <tr>
            {COLUMNS.map((column) => (
              <Th
                key={column.key}
                numeric={column.key !== "label"}
                sort={sort.key === column.key ? sort.direction : "none"}
                onSort={() => sortBy(column.key, column.first)}
              >
                {column.label}
              </Th>
            ))}
          </tr>
        </thead>
        <tbody>
          {shown.map((cell) => (
            <tr key={cell.id}>
              <Td className="min-w-72 font-mono text-xs break-words">
                {cell.label}{" "}
                {isStub(cell.label, llmProvider) && (
                  <Badge tone="warn">stub LLM</Badge>
                )}
                {cell.status !== "ok" && <StatusBadge status={cell.status} />}
              </Td>
              <Td numeric>{score(metric(cell, MRR))}</Td>
              <Td numeric>{score(metric(cell, "hit@5"))}</Td>
              <Td numeric>{score(metric(cell, "ndcg@10"))}</Td>
              <Td numeric>{formatMs(p50(cell))}</Td>
              <Td numeric>{formatUsd(costPerQuery(cell))}</Td>
            </tr>
          ))}
        </tbody>
      </Table>
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
        <p>
          {shown.length} of {cells.length} configurations shown
          {failed > 0 ? `, ${failed} failed (listed last)` : ""}. Cost per query
          follows the sweep&apos;s price model, which adds a flat fee for any
          reranker, offline ones included.
        </p>
        {sorted.length > PAGE && (
          <Button size="sm" onClick={() => setAll(!all)}>
            {all ? `Show the first ${PAGE}` : `Show all ${sorted.length}`}
          </Button>
        )}
      </div>
    </div>
  );
}
