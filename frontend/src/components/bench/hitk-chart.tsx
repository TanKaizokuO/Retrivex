"use client";

import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { isStub } from "@/components/bench/results-table";
import { Table, Td, Th } from "@/components/ui/table";
import type { BenchCell } from "@/lib/api/types";
import { fixed3, metric, topByMrr } from "@/lib/bench";

const CUTOFFS = [1, 3, 5, 10];
const AXIS = { fill: "var(--muted)", fontSize: 12 };

function score(value: number | null): string {
  return value === null ? "Not available" : fixed3(value);
}

/** hit@k of the five configurations with the highest MRR@10, as bars and as a table. */
export function HitKChart({
  cells,
  llmProvider,
}: {
  cells: BenchCell[];
  llmProvider: string | null;
}) {
  const top = topByMrr(cells, 5);
  const data = top.map((cell, index) => ({
    rank: `#${index + 1}`,
    ...Object.fromEntries(
      CUTOFFS.map((k) => [`hit@${k}`, metric(cell, `hit@${k}`)]),
    ),
  }));
  return (
    <figure className="flex min-w-0 flex-col gap-2">
      <figcaption className="text-13">
        hit@k of the {top.length} configurations with the highest MRR@10: the
        share of answerable questions with a relevant chunk in the first k. In
        each group the bars are k = {CUTOFFS.join(", ")}, from left to right.
      </figcaption>
      <div
        aria-hidden
        className="rounded-md border border-border bg-surface p-2"
      >
        <ResponsiveContainer width="100%" height={260}>
          <BarChart data={data} margin={{ top: 8, right: 8, left: 0 }}>
            <CartesianGrid stroke="var(--border)" vertical={false} />
            <XAxis dataKey="rank" tick={AXIS} stroke="var(--border-strong)" />
            <YAxis
              domain={[0, 1]}
              tick={AXIS}
              stroke="var(--border-strong)"
              width={36}
            />
            <Tooltip
              isAnimationActive={false}
              cursor={{ fill: "var(--sunken)" }}
              contentStyle={{
                background: "var(--surface)",
                border: "1px solid var(--border-strong)",
                fontSize: 12,
              }}
              formatter={(value) => fixed3(Number(value))}
            />
            {/* Unsorted, or "hit@10" would sit between 1 and 3. */}
            <Legend itemSorter={null} wrapperStyle={{ fontSize: 12 }} />
            {CUTOFFS.map((k, index) => (
              <Bar
                key={k}
                dataKey={`hit@${k}`}
                fill={`var(--chart-${index + 1})`}
                isAnimationActive={false}
              />
            ))}
          </BarChart>
        </ResponsiveContainer>
      </div>
      <Table aria-label="hit@k of the best configurations">
        <thead>
          <tr>
            <Th>Configuration</Th>
            {CUTOFFS.map((k) => (
              <Th key={k} numeric>
                hit@{k}
              </Th>
            ))}
          </tr>
        </thead>
        <tbody>
          {top.map((cell, index) => (
            <tr key={cell.id}>
              <Td className="min-w-72 font-mono text-xs break-words">
                #{index + 1} {cell.label}
                {isStub(cell.label, llmProvider) ? " (stub LLM)" : ""}
              </Td>
              {CUTOFFS.map((k) => (
                <Td key={k} numeric>
                  {score(metric(cell, `hit@${k}`))}
                </Td>
              ))}
            </tr>
          ))}
        </tbody>
      </Table>
    </figure>
  );
}
