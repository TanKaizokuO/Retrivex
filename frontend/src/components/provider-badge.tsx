import type { ComponentProps } from "react";

import { Badge } from "@/components/ui/badge";

/** The offline providers, whose output must never pass for a real model's. */
const OFFLINE: Record<string, string> = {
  fake: "Stub LLM",
  retrivex: "Offline hash embedder",
};

export function ProviderBadge({
  provider,
  stub,
  ...props
}: ComponentProps<"span"> & {
  provider: string;
  /** What the stub language model is called here, where "Stub LLM" is not the word. */
  stub?: string;
}) {
  const offline = provider === "fake" && stub ? stub : OFFLINE[provider];
  return (
    <Badge {...props} tone={offline ? "warn" : "neutral"}>
      {offline ?? <span className="font-mono">{provider}</span>}
    </Badge>
  );
}
