import { useId } from "react";

import { Badge } from "@/components/ui/badge";
import type { Strategy } from "@/lib/api/types";
import {
  ACCURACY_LABELS,
  COMPLEXITY_LABELS,
  COST_LABELS,
  LATENCY_LABELS,
} from "@/lib/guide";
import { cn } from "@/lib/utils";

/** LLM, GPU and availability, always as text. */
export function StrategyBadges({ strategy }: { strategy: Strategy }) {
  return (
    <span className="flex flex-wrap gap-1">
      <Badge tone={strategy.requires_llm ? "info" : "neutral"}>
        {strategy.requires_llm ? "Needs an LLM" : "No LLM"}
      </Badge>
      <Badge tone={strategy.requires_gpu ? "info" : "neutral"}>
        {strategy.requires_gpu ? "Needs a GPU" : "No GPU"}
      </Badge>
      {!strategy.available && <Badge tone="warn">Unavailable</Badge>}
    </span>
  );
}

export function StrategyCard({
  strategy,
  compare,
  selected,
  onClick,
}: {
  strategy: Strategy;
  /** Compare mode: the card is a toggle. */
  compare: boolean;
  selected: boolean;
  onClick: () => void;
}) {
  const nameId = useId();
  const detailsId = useId();
  const ratings = [
    ["Complexity", COMPLEXITY_LABELS[strategy.complexity]],
    ["Latency", LATENCY_LABELS[strategy.latency]],
    ["Cost", COST_LABELS[strategy.cost]],
    ["Accuracy tier", ACCURACY_LABELS[strategy.accuracy_tier]],
  ];
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={compare ? selected : undefined}
      aria-labelledby={nameId}
      aria-describedby={detailsId}
      className={cn(
        // The margin keeps a focused card clear of the compare bar, which sticks to the top.
        "flex h-full w-full min-w-0 cursor-pointer scroll-mt-40 flex-col items-stretch gap-2 rounded-md border bg-surface p-4 text-left break-words hover:border-border-strong",
        selected ? "border-accent bg-accent-soft" : "border-border",
      )}
    >
      <span className="flex items-start justify-between gap-2">
        <span id={nameId} className="min-w-0 text-base font-semibold">
          {strategy.name}
        </span>
        {selected && <Badge tone="accent">Selected</Badge>}
      </span>
      <span id={detailsId} className="flex flex-1 flex-col gap-2">
        <span className="flex-1 text-13 text-muted">{strategy.summary}</span>
        <span className="grid grid-cols-2 gap-x-3 gap-y-1 text-13">
          {ratings.map(([label, value]) => (
            <span key={label} className="flex min-w-0 flex-col">
              <span className="text-xs text-muted">{label}</span>
              <span className="font-medium">{value}</span>
            </span>
          ))}
        </span>
        <StrategyBadges strategy={strategy} />
        {!strategy.available && (
          <span className="text-xs text-muted">
            Unavailable:{" "}
            {strategy.unavailable_reason ?? "no reason was given"}
          </span>
        )}
      </span>
    </button>
  );
}
