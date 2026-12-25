"use client";

import { useStore } from "zustand";

import { useBuilder } from "@/components/builder/context";
import { Facts, labelOf } from "@/components/project/facts";
import { Measured } from "@/components/project/recommendation-view";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { toast } from "@/components/ui/toast";
import type { PipelineChoices, Recommendation } from "@/lib/api/types";
import { formatUsd } from "@/lib/format";
import type { PipelineGraph } from "@/lib/pipeline-graph";
import type { NotApplied } from "@/lib/recommendation-graph";

export interface Applying {
  recommendation: Recommendation;
  graph: PipelineGraph;
  notApplied: NotApplied[];
  /** The pipeline's new name when the canvas is replaced; a merge keeps the name. */
  name: string;
}

/** What would be applied, and what of the recommendation would not. */
export function RecommendationSummary({ applying }: { applying: Applying }) {
  const { vocabulary } = useBuilder();
  const { recommendation, graph, notApplied, name } = applying;
  const config = (type: string) =>
    graph.nodes.find((n) => n.type === type)?.config as
      Record<string, unknown> | undefined;
  const label = (stage: string, id: unknown) =>
    typeof id === "string"
      ? labelOf(vocabulary, stage, id)
      : "The server's default";
  const chunker = config("chunker") ?? {};
  const retriever = config("retriever") ?? {};
  const reranker = config("reranker");
  const rewrite = retriever.augmentation as PipelineChoices["retrieval"]["augmentation"];
  const { estimates, warnings, measured } = recommendation;

  return (
    <div className="flex min-w-0 flex-col gap-3 text-13">
      <Facts
        items={[
          ["Name", name],
          [
            "Chunking",
            chunker.primary
              ? `${label("chunking", chunker.primary)}, ${String(chunker.chunk_size)} characters, overlap ${String(chunker.overlap)}`
              : label("chunking", undefined),
          ],
          ["Embedding", label("embedding", config("embedder")?.model)],
          [
            "Retrieval",
            rewrite
              ? `${label("retrieval", retriever.primary)}, with ${label("retrieval", rewrite === "expansion" ? "query_expansion" : rewrite)}`
              : label("retrieval", retriever.primary),
          ],
          [
            "Reranking",
            reranker ? label("reranking", reranker.primary) : "None",
          ],
          ["Nodes", String(graph.nodes.length)],
        ]}
      />
      {warnings.map((warning, at) => (
        <p key={at} className="wrap-anywhere text-warn">
          {warning}
        </p>
      ))}
      {notApplied.length > 0 && (
        <section aria-label="Not applied">
          <h3 className="font-semibold">Not applied</h3>
          <ul className="flex flex-col gap-1">
            {notApplied.map((entry, at) => (
              <li key={at} className="wrap-anywhere">
                Not applied: {entry.name}, {entry.reason}
              </li>
            ))}
          </ul>
        </section>
      )}
      <section aria-label="Estimates">
        <h3 className="font-semibold">Estimates, not measurements</h3>
        <Facts
          items={[
            ["Latency per query", estimates.latency_text],
            ["Cost per query", formatUsd(estimates.cost_per_query_usd)],
          ]}
        />
        {!estimates.prices_verified && (
          <p className="text-muted">Prices are not verified.</p>
        )}
      </section>
      {measured && <Measured measured={measured} />}
    </div>
  );
}

/** Apply on an empty canvas; else Cancel, Merge or Replace. Each is one undo step. */
export function ApplyButtons({
  applying,
  onDone,
  onCancel,
}: {
  applying: Applying;
  onDone: () => void;
  onCancel: () => void;
}) {
  const { store, rules } = useBuilder();
  const empty = useStore(store, (s) => s.nodes.length === 0);
  const done = () => {
    onDone();
    toast.success("Recommendation applied. Undo takes it back.");
  };
  const replace = () => {
    store.getState().replaceGraph(applying.graph, applying.name);
    done();
  };
  return (
    <>
      <Button onClick={onCancel}>Cancel</Button>
      {empty ? (
        <Button variant="primary" onClick={replace}>
          Apply
        </Button>
      ) : (
        <>
          <Button
            onClick={() => {
              store.getState().mergeGraph(applying.graph, rules);
              done();
            }}
          >
            Merge
          </Button>
          <Button variant="primary" onClick={replace}>
            Replace
          </Button>
        </>
      )}
    </>
  );
}

/** What the choice between Replace and Merge means; nothing on an empty canvas. */
export function ApplyChoice() {
  const { store } = useBuilder();
  const empty = useStore(store, (s) => s.nodes.length === 0);
  if (empty) return null;
  return (
    <p className="mt-3 text-13 text-muted">
      The canvas has nodes. Replace puts these in their place. Merge keeps them
      and your pipeline&apos;s name, copies these settings onto nodes of the same
      type and adds the types that are missing.
    </p>
  );
}

export function ApplyDialog({
  applying,
  open,
  onOpenChange,
  note,
}: {
  applying: Applying;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Said above the summary. */
  note?: string | null;
}) {
  const close = () => onOpenChange(false);
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="Load recommendation"
      footer={
        <ApplyButtons applying={applying} onDone={close} onCancel={close} />
      }
    >
      {note && <p className="mb-3 text-13 text-warn">{note}</p>}
      <RecommendationSummary applying={applying} />
      <ApplyChoice />
    </Dialog>
  );
}
