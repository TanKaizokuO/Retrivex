import type { ReactNode } from "react";

import { Table, Td, Th } from "@/components/ui/table";
import type { Strategy } from "@/lib/api/types";
import {
  ACCURACY_LABELS,
  CATEGORY_LABELS,
  COMPLEXITY_LABELS,
  COST_LABELS,
  LATENCY_LABELS,
} from "@/lib/guide";

function list(items: string[]): ReactNode {
  return (
    <ul className="list-disc pl-4">
      {items.map((item) => (
        <li key={item}>{item}</li>
      ))}
    </ul>
  );
}

const ROWS: [string, (strategy: Strategy) => ReactNode][] = [
  ["Summary", (s) => s.summary],
  ["Complexity", (s) => COMPLEXITY_LABELS[s.complexity]],
  ["Latency", (s) => LATENCY_LABELS[s.latency]],
  ["Cost", (s) => COST_LABELS[s.cost]],
  ["Accuracy tier", (s) => ACCURACY_LABELS[s.accuracy_tier]],
  ["Requires LLM", (s) => (s.requires_llm ? "Yes" : "No")],
  ["Requires GPU", (s) => (s.requires_gpu ? "Yes" : "No")],
  ["Tradeoffs", (s) => s.tradeoffs],
  ["Pro tip", (s) => s.pro_tip],
  ["When to use", (s) => list(s.use_when)],
  ["Best for", (s) => list(s.best_for)],
];

/** The chosen strategies side by side. It scrolls sideways when narrow. */
export function CompareTable({ strategies }: { strategies: Strategy[] }) {
  // The row names stay put while the columns scroll under them.
  const stick = "sticky left-0 w-28 align-top";
  return (
    <Table aria-label="Comparison of the selected strategies">
      <thead>
        <tr>
          <Th className={`${stick} bg-sunken py-2`}>Property</Th>
          {strategies.map((s) => (
            <Th key={`${s.category}/${s.id}`} className="py-2 align-top">
              {/* The width holds the column open; a narrow screen scrolls instead. */}
              <span className="block min-w-44 text-13 font-semibold text-fg">
                {s.name}
              </span>
              <span className="block font-normal">
                {CATEGORY_LABELS[s.category]}
              </span>
              {!s.available && (
                <span className="block font-normal text-warn">
                  Unavailable: {s.unavailable_reason ?? "no reason was given"}
                </span>
              )}
            </Th>
          ))}
        </tr>
      </thead>
      <tbody>
        {ROWS.map(([label, value]) => (
          <tr key={label}>
            <Th scope="row" className={`${stick} bg-surface py-1.5`}>
              {label}
            </Th>
            {strategies.map((s) => (
              <Td key={`${s.category}/${s.id}`} className="align-top break-words">
                {value(s)}
              </Td>
            ))}
          </tr>
        ))}
      </tbody>
    </Table>
  );
}
