"use client";

import { useId, type ComponentProps } from "react";

import { cn } from "@/lib/utils";

export type ProgressProps = ComponentProps<"div"> & {
  /** 0 to 100. */
  value: number;
  label: string;
};

export function Progress({ value, label, className, ...props }: ProgressProps) {
  const labelId = useId();
  const percent = Math.round(Math.min(100, Math.max(0, value || 0)));
  return (
    <div {...props} className={cn("flex min-w-0 flex-col gap-1", className)}>
      <div className="flex justify-between gap-2 text-xs text-muted">
        <span id={labelId} className="break-words">
          {label}
        </span>
        <span aria-hidden className="font-mono tabular-nums">
          {percent}%
        </span>
      </div>
      <div
        role="progressbar"
        aria-labelledby={labelId}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        className="h-1.5 overflow-hidden rounded-full bg-border"
      >
        <div
          className="h-full bg-accent transition-[width]"
          style={{ width: `${percent}%` }}
        />
      </div>
    </div>
  );
}
