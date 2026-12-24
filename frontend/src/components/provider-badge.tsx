import type { ComponentProps } from "react";

import { Badge } from "@/components/ui/badge";

/** The offline providers, whose output must never pass for a real model's. */
const OFFLINE: Record<string, string> = {
  fake: "Stub LLM",
  retrivex: "Offline hash embedder",
};

export function ProviderBadge({
  provider,
  ...props
}: ComponentProps<"span"> & { provider: string }) {
  const offline = OFFLINE[provider];
  return (
    <Badge {...props} tone={offline ? "warn" : "neutral"}>
      {offline ?? <span className="font-mono">{provider}</span>}
    </Badge>
  );
}
