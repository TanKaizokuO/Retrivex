"use client";

import type { ComponentType } from "react";
import { useStore } from "zustand";

import { ChunkerForm } from "@/components/builder/config/chunker-form";
import { EmbedderForm } from "@/components/builder/config/embedder-form";
import { GeneratorForm } from "@/components/builder/config/generator-form";
import { RerankerForm } from "@/components/builder/config/reranker-form";
import { RetrieverForm } from "@/components/builder/config/retriever-form";
import { SourceForm } from "@/components/builder/config/source-form";
import { VectorStoreForm } from "@/components/builder/config/vector-store-form";
import { useBuilder } from "@/components/builder/context";
import type { NodeConfigProps } from "@/components/builder/slots";
import { cn } from "@/lib/utils";

const FORMS: Record<string, ComponentType<NodeConfigProps>> = {
  source: SourceForm,
  chunker: ChunkerForm,
  embedder: EmbedderForm,
  vector_store: VectorStoreForm,
  retriever: RetrieverForm,
  reranker: RerankerForm,
  generator: GeneratorForm,
};

/** More than this of a node's output is not drawn. */
export const PREVIEW_CHARS = 20_000;

/** What the node gave in the last run, as text. */
function Output({ nodeId }: { nodeId: string }) {
  const { store } = useBuilder();
  const preview = useStore(store, (s) => s.previews[nodeId]);
  if (preview === undefined) {
    return <p className="text-13 text-muted">No preview data available yet</p>;
  }
  const text = JSON.stringify(preview, null, 2);
  return (
    <details>
      <summary className="cursor-pointer text-13">Output of the last run</summary>
      <pre
        tabIndex={0}
        aria-label="Output of the last run"
        className="mt-1 max-h-72 overflow-auto rounded-sm border border-border bg-sunken p-2 font-mono text-xs whitespace-pre-wrap wrap-anywhere"
      >
        {text.slice(0, PREVIEW_CHARS)}
      </pre>
      {text.length > PREVIEW_CHARS && (
        <p className="text-xs text-muted">
          Cut at {PREVIEW_CHARS.toLocaleString("en-US")} characters.
        </p>
      )}
    </details>
  );
}

/** What the last check says about this node, next to the settings that can put it right. */
function Problems({ nodeId }: { nodeId: string }) {
  const { store } = useBuilder();
  const report = useStore(store, (s) => s.report);
  const own = [...(report?.errors ?? []), ...(report?.warnings ?? [])].filter(
    (issue) => issue.node_id === nodeId,
  );
  if (own.length === 0) return null;
  return (
    <ul aria-label="Problems of this node" className="flex flex-col gap-1">
      {own.map((issue, at) => (
        <li
          key={at}
          dir="auto"
          className={cn(
            "text-13 wrap-anywhere",
            report!.errors.includes(issue) ? "text-danger" : "text-warn",
          )}
        >
          {issue.field ? `${issue.field}: ` : ""}
          {issue.message}
        </li>
      ))}
    </ul>
  );
}

/** The settings of the selected node; every change applies at once. */
export function ConfigPanel(props: NodeConfigProps) {
  const Form = FORMS[props.type];
  return (
    <div className="flex min-w-0 flex-col gap-3 border-b border-border pb-3">
      {Form ? (
        <Form {...props} />
      ) : (
        <p className="text-13 text-muted">
          No configuration available for this node type.
        </p>
      )}
      <Problems nodeId={props.nodeId} />
      <Output nodeId={props.nodeId} />
    </div>
  );
}
