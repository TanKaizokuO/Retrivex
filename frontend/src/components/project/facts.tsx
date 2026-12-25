import type { ReactNode } from "react";

import type { Vocabulary } from "@/lib/api/types";

/** Names and values, one pair to a line; a pair without a value is left out. */
export function Facts({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="flex min-w-0 flex-col gap-1 text-13">
      {items
        .filter(([, value]) => value !== null && value !== "")
        .map(([term, value]) => (
          <div key={term} className="flex min-w-0 flex-wrap gap-x-2">
            <dt className="text-muted">{term}</dt>
            <dd className="min-w-0 wrap-anywhere">{value}</dd>
          </div>
        ))}
    </dl>
  );
}

/** "heading_based" as words. */
export const spaced = (value: string) => value.replaceAll("_", " ");

const dateTime = new Intl.DateTimeFormat("en-GB", {
  dateStyle: "medium",
  timeStyle: "short",
});

/** "12 Dec 2026, 14:05" in the reader's time, or "Not available". */
export function when(iso: string | null | undefined): string {
  const at = iso ? Date.parse(iso) : Number.NaN;
  return Number.isNaN(at) ? "Not available" : dateTime.format(at);
}

/** The label a technique or model has in the vocabulary, or its id. */
export function labelOf(
  vocabulary: Vocabulary | undefined,
  stage: string,
  id: string,
): string {
  return (
    vocabulary?.stages[stage]?.find((technique) => technique.id === id)
      ?.label ?? spaced(id)
  );
}
