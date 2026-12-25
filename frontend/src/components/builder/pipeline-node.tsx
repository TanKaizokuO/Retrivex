"use client";

import { Handle, Position, type NodeProps } from "@xyflow/react";
import { Eye, Info, Trash2 } from "lucide-react";
import { memo } from "react";
import { useStore } from "zustand";

import { useBuilder } from "@/components/builder/context";
import {
  groupColor,
  NODE_INFO,
  nodeSummary,
  nodeTitles,
  primaryOf,
  runStatusText,
} from "@/components/builder/node-info";
import { QUIET, TechniqueList } from "@/components/builder/technique-list";
import type { BuilderNode, NodeRunState } from "@/components/builder/types";
import { $api } from "@/lib/api/client";
import { cn } from "@/lib/utils";

const RINGS: Record<NodeRunState["status"], string> = {
  pending: "outline-2 outline-dashed outline-border-strong",
  running: "outline-2 outline-info",
  completed: "outline-2 outline-ok",
  error: "outline-2 outline-danger",
  not_run: "",
};

const ICON_BUTTON = "cursor-pointer rounded-sm p-1 hover:bg-sunken";

/** The names of the documents a source node selects, once they are known. */
function useDocumentNames(
  projectId: string | null,
  ids: readonly string[] | null,
): string[] | null {
  const documents = $api.useQuery(
    "get",
    "/api/v1/projects/{project_id}/documents",
    {
      params: {
        path: { project_id: projectId ?? "" },
        query: { per_page: 100 },
      },
    },
    { enabled: Boolean(projectId && ids?.length) },
  );
  if (!ids || !documents.data) return null;
  const names = new Map(documents.data.items.map((d) => [d.id, d.filename]));
  return ids.map((id) => names.get(id) ?? "Another document");
}

export const PipelineNode = memo(function PipelineNode({
  id,
  type,
  data,
  selected,
}: NodeProps<BuilderNode>) {
  const { store, rules, vocabulary, openGuide } = useBuilder();
  const title = useStore(
    store,
    (s) => nodeTitles(s.nodes, rules).get(id) ?? "",
  );
  const run = useStore(store, (s) => s.runStates[id]);
  // What the run says may be of another graph than the one shown.
  const outdated = useStore(store, (s) => {
    const state = s.runStates[id];
    // A node the run does not hold says nothing of it.
    if (!state || (state.status === "not_run" && !state.message)) return null;
    if (s.version !== undefined && (s.runVersion ?? s.version) !== s.version) {
      return `version ${s.runVersion}`;
    }
    return s.dirty ? "before your changes" : null;
  });
  const faulty = useStore(store, (s) =>
    Boolean(s.report?.errors.some((issue) => issue.node_id === id)),
  );
  const previewed = useStore(store, (s) => s.previews[id] !== undefined);
  const projectId = useStore(store, (s) => s.projectId);
  const fed = useStore(store, (s) => s.edges.some((e) => e.target === id));
  const feeds = useStore(store, (s) => s.edges.some((e) => e.source === id));
  const config = data.config ?? {};
  const info = NODE_INFO[type];
  const Icon = info.icon;
  const documents = useDocumentNames(
    projectId,
    type === "source" && config.mode === "documents"
      ? ((config.document_ids as string[] | undefined) ?? [])
      : null,
  );
  const summary = nodeSummary(vocabulary, type, config, {
    hasProject: projectId !== null,
    documents,
  });

  return (
    <div
      className={cn(
        "w-60 rounded-md border bg-surface text-13 text-fg",
        selected ? "border-accent" : "border-border-strong",
        selected && "shadow-overlay",
        faulty && RINGS.error,
        run && RINGS[run.status],
        // React Flow focuses its own wrapper around this card.
        "[:focus-visible>&]:outline-2 [:focus-visible>&]:outline-offset-2 [:focus-visible>&]:outline-accent",
      )}
    >
      {/* A source takes no input. A stored edge into it is still drawn, so the handle is there. */}
      <Handle
        type="target"
        position={Position.Left}
        className={cn("size-3!", type === "source" && !fed && "invisible")}
        isConnectable={type !== "source"}
        title="Input"
      />
      <div className="flex items-start gap-1 px-2 pt-1.5">
        <Icon
          aria-hidden
          className="mt-1 size-4 shrink-0"
          style={{ color: groupColor(rules, type) }}
        />
        <span
          dir="auto"
          className="min-w-0 flex-1 py-0.5 font-semibold wrap-anywhere"
        >
          {title}
        </span>
        <span className={cn(QUIET, "flex shrink-0")}>
          {previewed && (
            <button
              type="button"
              className={ICON_BUTTON}
              aria-label={`Show the preview of ${title}`}
              onClick={() => store.getState().select(id)}
            >
              <Eye aria-hidden className="size-4" />
            </button>
          )}
          {info.stage && (
            <button
              type="button"
              className={ICON_BUTTON}
              aria-label={`About the technique of ${title}`}
              onClick={() =>
                openGuide({
                  category: info.stage!,
                  id: primaryOf(vocabulary, type, config),
                })
              }
            >
              <Info aria-hidden className="size-4" />
            </button>
          )}
          <button
            type="button"
            className={ICON_BUTTON}
            aria-label={`Delete ${title}`}
            onClick={(event) => {
              // The button goes with the node: the focus goes to the canvas, as for the key.
              const canvas = event.currentTarget.closest<HTMLElement>(
                '[role="region"]',
              );
              store.getState().removeNode(id);
              canvas?.focus();
            }}
          >
            <Trash2 aria-hidden className="size-4" />
          </button>
        </span>
      </div>
      <p dir="auto" className="px-2 pb-1 text-xs text-muted wrap-anywhere">
        {summary}
      </p>
      {/* The ring alone would say it by colour only. */}
      {faulty && <p className="px-2 pb-1 text-xs text-danger">Has an error</p>}
      {info.stage && <TechniqueList nodeId={id} type={type} config={config} />}
      <p
        className={cn(
          "border-t border-border px-2 py-1 text-xs wrap-anywhere",
          run?.status === "error" ? "text-danger" : "text-muted",
        )}
      >
        {runStatusText(run)}
        {outdated && ` (${outdated})`}
      </p>
      <Handle
        type="source"
        position={Position.Right}
        className={cn("size-3!", type === "generator" && !feeds && "invisible")}
        isConnectable={type !== "generator"}
        title="Output"
      />
    </div>
  );
});
