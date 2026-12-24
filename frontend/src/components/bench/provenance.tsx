import type { ComponentProps } from "react";

import { ProviderBadge } from "@/components/provider-badge";
import { Badge } from "@/components/ui/badge";
import type { Source } from "@/lib/bench";
import { cn } from "@/lib/utils";

/**
 * Where the figures below come from: embedder, language model, who wrote the questions and labels,
 * commit and date. Put one above every table and chart.
 */
export function Provenance({
  of,
  className,
  ...props
}: Omit<ComponentProps<"ul">, "children"> & { of: Source }) {
  const counts = of.golden_counts;
  return (
    <ul
      aria-label="Source of these figures"
      {...props}
      className={cn(
        "flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted",
        className,
      )}
    >
      {of.in_sample === true && (
        <li>
          <Badge tone="warn">In-sample</Badge>
        </li>
      )}
      {of.in_sample === false && (
        <li>
          <Badge tone="accent">Held-out</Badge>
        </li>
      )}
      <li className="min-w-0 break-all">
        Embedder <span className="font-mono">{of.embedder}</span>{" "}
        {of.embedding_provider ? (
          <ProviderBadge provider={of.embedding_provider} />
        ) : (
          "(provider not recorded)"
        )}
      </li>
      {of.embedding_provider === "retrivex" && (
        <li>Token hashing, not a semantic model</li>
      )}
      <li>
        LLM{" "}
        {of.llm_provider ? (
          <ProviderBadge provider={of.llm_provider} />
        ) : (
          "not recorded"
        )}
      </li>
      <li>Labels: {of.label_source ?? "not recorded"}</li>
      {counts && (
        <li>
          {counts.curated} curated, {counts.synthetic} synthetic questions
        </li>
      )}
      {of.git_sha && (
        <li>
          Commit <span className="font-mono">{of.git_sha}</span>
        </li>
      )}
      {of.generated_at && (
        <li className="font-mono">{of.generated_at.slice(0, 10)}</li>
      )}
      {of.source && (
        <li className="break-all">
          File <span className="font-mono">bench/results/{of.source}</span>
        </li>
      )}
    </ul>
  );
}
