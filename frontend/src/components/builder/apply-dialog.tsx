"use client";

import { useStore } from "zustand";

import { useBuilder } from "@/components/builder/context";
import { mergeInto, replacementFor } from "@/components/builder/merge-graph";
import { Facts, labelOf } from "@/components/project/facts";
import { Measured } from "@/components/project/recommendation-view";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { toast } from "@/components/ui/toast";
import { typeLabel } from "@/lib/connection-rules";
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

type Picks = readonly { type: string; config?: Record<string, unknown> }[];

/** What a graph runs: the settings of the first node of each type, in words. */
function usePicks(nodes: Picks): [string, string][] {
  const { vocabulary } = useBuilder();
  const config = (type: string) => nodes.find((n) => n.type === type)?.config;
  const label = (stage: string, id: unknown) =>
    typeof id === "string"
      ? labelOf(vocabulary, stage, id)
      : "The server's default";
  const source = config("source") ?? {};
  const chosen = (source.document_ids as string[] | undefined)?.length ?? 0;
  const chunker = config("chunker") ?? {};
  const retriever = config("retriever") ?? {};
  const rewrite =
    retriever.augmentation as PipelineChoices["retrieval"]["augmentation"];
  const reranked = nodes.some((n) => n.type === "reranker");

  return [
    [
      "Documents",
      source.mode !== "documents"
        ? "All of the project's documents"
        : chosen === 0
          ? "None chosen"
          : `${chosen} chosen ${chosen === 1 ? "document" : "documents"}`,
    ],
    [
      "Chunking",
      [
        label("chunking", chunker.primary),
        chunker.chunk_size != null &&
          `${String(chunker.chunk_size)} characters`,
        chunker.overlap != null && `overlap ${String(chunker.overlap)}`,
      ]
        .filter(Boolean)
        .join(", "),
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
      reranked ? label("reranking", config("reranker")?.primary) : "None",
    ],
    ["Nodes", String(nodes.length)],
  ];
}

/** What would be applied, and what of the recommendation would not. */
export function RecommendationSummary({ applying }: { applying: Applying }) {
  const { store } = useBuilder();
  const canvas = useStore(store, (s) => s.nodes);
  const { recommendation, graph, notApplied, name } = applying;
  const picks = usePicks(replacementFor(canvas, graph).nodes as Picks);
  const { estimates, warnings, measured } = recommendation;

  return (
    <div className="flex min-w-0 flex-col gap-3 text-13">
      <Facts items={[["Name", name], ...picks]} />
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
    const { nodes, replaceGraph } = store.getState();
    replaceGraph(replacementFor(nodes, applying.graph), applying.name);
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

/** What a merge would give, and what of the canvas it would leave as it is. */
function MergePreview({ applying }: { applying: Applying }) {
  const { store, rules, vocabulary } = useBuilder();
  const nodes = useStore(store, (s) => s.nodes);
  const edges = useStore(store, (s) => s.edges);
  const merged = mergeInto({ nodes, edges }, applying.graph, rules);
  const picks = usePicks(
    merged.nodes.map((n) => ({
      type: n.type as string,
      config: n.data.config,
    })),
  );
  const has = (type: string) => applying.graph.nodes.some((n) => n.type === type);
  const reranker = nodes.find((n) => n.type === "reranker");
  const several = applying.graph.nodes.flatMap(({ type }) => {
    const count = nodes.filter((n) => n.type === type).length;
    return count > 1 ? [{ type, count }] : [];
  });
  return (
    <section aria-label="If you merge" className="flex min-w-0 flex-col gap-1">
      <h3 className="font-semibold text-fg">If you merge</h3>
      <Facts items={picks} />
      {reranker && !has("reranker") && (
        <p className="wrap-anywhere">
          Your reranker stays:{" "}
          {typeof reranker.data.config?.primary === "string"
            ? labelOf(vocabulary, "reranking", reranker.data.config.primary)
            : "the server's default"}
          .
        </p>
      )}
      {several.map(({ type, count }) => (
        <p key={type}>
          Only the first {typeLabel(rules, type)} is changed: the canvas has{" "}
          {count}.
        </p>
      ))}
    </section>
  );
}

/** What the choice between Replace and Merge means; nothing on an empty canvas. */
export function ApplyChoice({ applying }: { applying: Applying }) {
  const { store } = useBuilder();
  const empty = useStore(store, (s) => s.nodes.length === 0);
  if (empty) return null;
  return (
    <div className="mt-3 flex min-w-0 flex-col gap-2 text-13">
      <p className="text-muted">
        The canvas has nodes. Replace puts these in their place and keeps your
        choice of documents. Merge keeps your nodes and your pipeline&apos;s
        name, copies these settings onto nodes of the same type and adds the
        types that are missing.
      </p>
      <MergePreview applying={applying} />
    </div>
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
      <ApplyChoice applying={applying} />
    </Dialog>
  );
}
