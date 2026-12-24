import { Badge } from "@/components/ui/badge";
import type { Dataset, GoldenItem } from "@/lib/api/types";

const DATASET = {
  manual: "Manual",
  imported: "Imported",
  synthetic: "Synthetic",
} as const;

/** How the dataset was made. Not the same as who wrote an item. */
export function DatasetSourceBadge({ source }: { source: Dataset["source"] }) {
  return (
    <Badge tone={source === "synthetic" ? "warn" : "neutral"}>
      {DATASET[source]}
    </Badge>
  );
}

/** Who wrote one item. */
export function ItemSourceBadge({ source }: { source: GoldenItem["source"] }) {
  return source === "synthetic" ? (
    <Badge tone="warn">Synthetic</Badge>
  ) : (
    <Badge tone="info">Curated</Badge>
  );
}

export function unresolvedMessage(count: number): string {
  return count === 1
    ? "1 quote was not found in the project's documents; it scores as a miss."
    : `${count} quotes were not found in the project's documents; they score as misses.`;
}
