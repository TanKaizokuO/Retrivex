"use client";

import {
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { Badge } from "@/components/ui/badge";
import type { BenchCell } from "@/lib/api/types";
import {
  costPerQuery,
  displayLabel,
  fixed3,
  metric,
  MRR,
  paretoFront,
} from "@/lib/bench";
import { formatUsd } from "@/lib/format";

interface Point {
  cost: number;
  mrr: number;
  label: string;
  stub: boolean;
}

function point(cell: BenchCell): Point[] {
  const cost = costPerQuery(cell);
  const mrr = metric(cell, MRR);
  return cost === null || mrr === null
    ? []
    : [{ cost, mrr, label: cell.label, stub: cell.stub_llm }];
}

const AXIS = { fill: "var(--muted)", fontSize: 12 };

export function PointTip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: readonly { payload?: Point }[];
}) {
  const at = payload?.[0]?.payload;
  if (!active || !at) return null;
  return (
    <div className="max-w-64 rounded-sm border border-border-strong bg-surface p-2 text-xs shadow-overlay">
      <p className="font-mono break-words">{displayLabel(at.label)}</p>
      {at.stub && <Badge tone="warn">stub LLM</Badge>}
      <p>
        MRR@10 {fixed3(at.mrr)}, {formatUsd(at.cost)} per query
      </p>
    </div>
  );
}

/** MRR@10 against cost per query, with the front computed on those two axes. */
export function ParetoChart({ cells }: { cells: BenchCell[] }) {
  const front = paretoFront(cells);
  const onFront = new Set(front.map((cell) => cell.id));
  const points = cells.flatMap(point);
  const unpriced = cells.filter(
    (cell) => cell.status === "ok" && costPerQuery(cell) === null,
  ).length;
  return (
    <figure className="flex min-w-0 flex-col gap-2">
      <div
        aria-hidden
        className="rounded-md border border-border bg-surface p-2"
      >
        <ResponsiveContainer width="100%" height={300}>
          {/* Hidden from screen readers, so nothing in it may take the focus. */}
          <ScatterChart
            accessibilityLayer={false}
            margin={{ top: 8, right: 16, bottom: 20, left: 0 }}
          >
            <CartesianGrid stroke="var(--border)" />
            <XAxis
              type="number"
              dataKey="cost"
              name="Cost per query"
              tick={AXIS}
              stroke="var(--border-strong)"
              tickFormatter={(value: number) => formatUsd(value)}
              // All free would otherwise draw an axis up to dollars.
              domain={[0, (max: number) => (max > 0 ? max : 0.001)]}
              padding={{ left: 12, right: 12 }}
              label={{
                value: "Cost per query (USD)",
                position: "insideBottom",
                offset: -12,
                ...AXIS,
              }}
            />
            <YAxis
              type="number"
              dataKey="mrr"
              name="MRR@10"
              tick={AXIS}
              stroke="var(--border-strong)"
              domain={["auto", "auto"]}
              tickFormatter={(value: number) => value.toFixed(2)}
              width={44}
              label={{
                value: "MRR@10",
                angle: -90,
                position: "insideLeft",
                ...AXIS,
              }}
            />
            <Tooltip content={<PointTip />} isAnimationActive={false} />
            <Legend verticalAlign="top" wrapperStyle={{ fontSize: 12 }} />
            <Scatter
              name="Other configurations"
              data={cells.filter((c) => !onFront.has(c.id)).flatMap(point)}
              fill="var(--chart-1)"
              shape="circle"
              legendType="circle"
              isAnimationActive={false}
            />
            <Scatter
              name="On the Pareto front"
              data={front.flatMap(point)}
              fill="var(--chart-2)"
              line={{ stroke: "var(--chart-2)", strokeWidth: 2 }}
              shape="diamond"
              legendType="diamond"
              isAnimationActive={false}
            />
          </ScatterChart>
        </ResponsiveContainer>
      </div>
      <figcaption className="flex flex-col gap-1 text-13">
        <p>
          {front.length} of {points.length} priced configurations are on the
          front: no other has both at least their MRR@10 and at most their cost
          per query, with one of the two better.
          {unpriced > 0 ? ` ${unpriced} without a cost are left out.` : ""}
        </p>
        <ul aria-label="Configurations on the Pareto front" className="text-xs">
          {front.map((cell) => (
            <li key={cell.id} className="break-words">
              <span className="font-mono">{displayLabel(cell.label)}</span>
              {cell.stub_llm ? " (stub LLM)" : ""}: MRR@10{" "}
              {fixed3(cell.metrics[MRR])}, {formatUsd(costPerQuery(cell))} per
              query
            </li>
          ))}
        </ul>
        <p className="text-xs text-muted">
          The front is computed on the plotted axes. A front on total cost
          (indexing plus 1,000 queries) can list other configurations.
        </p>
      </figcaption>
    </figure>
  );
}
