import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

/** The lowest value of each band; below `medium` is low. */
export interface ScoreBands {
  high: number;
  medium: number;
}

const DEFAULT_BANDS: ScoreBands = { high: 0.8, medium: 0.6 };

export type ScoreBarProps = ComponentProps<"div"> & {
  /** 0 to 1; null when there is no score. */
  value: number | null | undefined;
  bands?: ScoreBands;
};

/** A score as a number, a word and a bar. */
export function ScoreBar({
  value,
  bands = DEFAULT_BANDS,
  className,
  ...props
}: ScoreBarProps) {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return (
      <div {...props} className={cn("text-13 text-muted", className)}>
        Not available
      </div>
    );
  }
  const band =
    value >= bands.high
      ? { word: "High", text: "text-ok", fill: "bg-ok" }
      : value >= bands.medium
        ? { word: "Medium", text: "text-warn", fill: "bg-warn" }
        : { word: "Low", text: "text-danger", fill: "bg-danger" };
  return (
    <div {...props} className={cn("flex items-center gap-2", className)}>
      <span className="font-mono text-13 tabular-nums">{value.toFixed(2)}</span>
      <span aria-hidden className="h-1.5 w-16 overflow-hidden rounded-full bg-border">
        <span
          className={cn("block h-full", band.fill)}
          style={{ width: `${Math.min(100, Math.max(0, value * 100))}%` }}
        />
      </span>
      <span className={cn("text-xs font-medium", band.text)}>{band.word}</span>
    </div>
  );
}
