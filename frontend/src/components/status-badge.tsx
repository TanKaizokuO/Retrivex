import type { ComponentProps } from "react";

import { Badge, type BadgeTone } from "@/components/ui/badge";

/** Document, job and run statuses, and the `ok`/`partial` family of result statuses. */
const TONES: Record<string, BadgeTone> = {
  ready: "ok",
  completed: "ok",
  ok: "ok",
  active: "ok",
  processing: "info",
  running: "info",
  pending: "neutral",
  queued: "neutral",
  draft: "neutral",
  cancelled: "neutral",
  skipped: "neutral",
  archived: "neutral",
  idle: "neutral",
  partial: "warn",
  degraded: "warn",
  failed: "danger",
  error: "danger",
};

/** The status as a word and a colour. An unknown one is shown as it is, in grey. */
export function StatusBadge({
  status,
  ...props
}: ComponentProps<"span"> & { status: string }) {
  const text = status.replaceAll("_", " ");
  return (
    <Badge {...props} tone={TONES[status] ?? "neutral"}>
      {text.charAt(0).toUpperCase() + text.slice(1)}
    </Badge>
  );
}
