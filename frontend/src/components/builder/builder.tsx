"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { useStore } from "zustand";
import { useShallow } from "zustand/react/shallow";

import { ConfigPanel } from "@/components/builder/config/panel";
import { BuilderContext, type BuilderEnv } from "@/components/builder/context";
import { CostPopover } from "@/components/builder/cost-popover";
import { ExportDialog } from "@/components/builder/export-dialog";
import { HealthBadge } from "@/components/builder/health-badge";
import {
  nodeTitles,
  pair,
  schemaDefault,
} from "@/components/builder/node-info";
import { Palette } from "@/components/builder/palette";
import { RecommendationLoader } from "@/components/builder/recommendation-loader";
import { RunBar } from "@/components/builder/run-bar";
import { RunFooter } from "@/components/builder/run-footer";
import { SaveButton } from "@/components/builder/save-button";
import { TesterPanel } from "@/components/builder/tester-panel";
import { SidePanel } from "@/components/builder/side-panel";
import type { BuilderSlots } from "@/components/builder/slots";
import {
  createBuilderStore,
  type BuilderStore,
} from "@/components/builder/store";
import type { BuilderSource } from "@/components/builder/types";
import { Toolbar } from "@/components/builder/toolbar";
import { Wizard } from "@/components/builder/wizard";
import { StrategyDrawer } from "@/components/guide/strategy-drawer";
import { LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import type { PipelineRules, Vocabulary } from "@/lib/api/types";
import { connectionProblem, refusedEdges } from "@/lib/connection-rules";
import type { StrategyRef } from "@/lib/guide";

// React Flow measures the page, so it is loaded and drawn in the browser only.
const Canvas = dynamic(
  () => import("@/components/builder/canvas").then((m) => m.Canvas),
  { ssr: false, loading: () => <LoadingState label="Loading the canvas" /> },
);

const SLOTS: BuilderSlots = {
  health: <HealthBadge />,
  cost: <CostPopover />,
  code: <ExportDialog />,
  run: <RunBar />,
  save: <SaveButton />,
  wizard: (
    <>
      <Wizard />
      <RecommendationLoader />
    </>
  ),
  config: ConfigPanel,
  footer: (
    <>
      <TesterPanel />
      <RunFooter />
    </>
  ),
};

// With a run shown, the columns give up the footer's height so it stays on screen.
// Under the page's header: a toolbar of up to two rows and the closed tester.
const HEIGHT = "lg:h-[calc(100dvh-12.5rem)] lg:min-h-112";
const HEIGHT_WITH_RUN = "lg:h-[calc(100dvh-26.5rem)] lg:min-h-112";

/**
 * Keys of the builder: delete, undo and redo. They never act while a field has focus, and only for
 * keys pressed inside the builder or with nothing focused.
 */
function useBuilderKeys(
  store: BuilderStore,
  root: React.RefObject<HTMLDivElement | null>,
  canvas: React.RefObject<HTMLDivElement | null>,
) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement;
      const nowhere = target === document.body;
      if (!nowhere && !root.current?.contains(target)) return;
      if (
        target.closest(
          "input:not([type=checkbox]), textarea, select, [contenteditable]",
        )
      ) {
        return;
      }
      const state = store.getState();
      const key = event.key.toLowerCase();
      if ((event.ctrlKey || event.metaKey) && !event.altKey) {
        if (key === "z" || (key === "y" && event.ctrlKey)) {
          event.preventDefault();
          if (key === "y" || event.shiftKey) state.redo();
          else state.undo();
        }
        return;
      }
      if (key !== "delete" && key !== "backspace") return;
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (!nowhere && !canvas.current?.contains(target)) return;
      // On a control inside a node the key is that control's: only the node itself reacts.
      const inNode = target.closest(".react-flow__node");
      const control = target.closest(
        "button, input, a[href], summary, [role=button], [role=checkbox], [role^=menuitem], [role=radio]",
      );
      if (inNode && control && control !== inNode && inNode.contains(control)) {
        return;
      }
      // What has the focus goes first, else what is selected.
      const edge =
        target.closest(".react-flow__edge")?.getAttribute("data-id") ?? null;
      const node =
        target.closest(".react-flow__node")?.getAttribute("data-id") ?? null;
      const doomedEdge =
        edge ??
        (node || state.selectedId
          ? null
          : (state.edges.find((e) => e.selected)?.id ?? null));
      const doomedNode = doomedEdge ? null : (node ?? state.selectedId);
      if (!doomedEdge && !doomedNode) return;
      event.preventDefault();
      if (doomedEdge) state.disconnect(doomedEdge);
      else state.removeNode(doomedNode!);
      canvas.current?.focus();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [store, root, canvas]);
}

/** The stored connections the rules refuse, in words: colour alone does not say it. */
function Refused({
  env,
  onRemoved,
}: {
  env: BuilderEnv;
  onRemoved: () => void;
}) {
  const { store, rules } = env;
  const lines = useStore(
    store,
    useShallow((s) => {
      const nodes = s.nodes.map((n) => ({ id: n.id, type: n.type as string }));
      const refused = refusedEdges(rules, nodes, s.edges);
      if (refused.size === 0) return [];
      const titles = nodeTitles(s.nodes, rules);
      return s.edges
        .filter((e) => refused.has(e.id))
        .map((edge) => {
          const why = connectionProblem(
            rules,
            nodes,
            s.edges.filter((other) => other !== edge),
            edge,
          );
          return `${edge.id}\n${titles.get(edge.source) ?? edge.source} to ${titles.get(edge.target) ?? edge.target}: ${why}`;
        });
    }),
  );
  if (lines.length === 0) return null;
  return (
    <section
      aria-label="Connections that are not allowed"
      className="border-b border-border bg-danger-soft px-3 py-2 text-13"
    >
      <h2 className="font-semibold text-danger">
        {lines.length === 1
          ? "1 connection is not allowed"
          : `${lines.length} connections are not allowed`}
      </h2>
      <ul className="flex max-h-32 flex-col gap-1 overflow-y-auto">
        {lines.map((line) => {
          const [id, text] = pair(line);
          return (
            <li key={id} className="flex items-center gap-2">
              <span dir="auto" className="min-w-0 wrap-anywhere">
                {text}
              </span>
              <Button
                size="sm"
                aria-label={`Remove connection: ${text}`}
                onClick={() => {
                  store.getState().disconnect(id);
                  onRemoved();
                }}
              >
                Remove
              </Button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

export function Builder({
  pipeline,
  rules,
  vocabulary,
  slots = SLOTS,
}: {
  pipeline: BuilderSource;
  rules: PipelineRules;
  vocabulary: Vocabulary;
  slots?: BuilderSlots;
}) {
  // Made once: the pipeline shown by one builder never changes (it is keyed by id).
  const [store] = useState(() =>
    createBuilderStore(pipeline, {
      defaults: (type, key) => schemaDefault(vocabulary, type, key),
    }),
  );
  const [guide, setGuide] = useState<StrategyRef | null>(null);
  const env = useMemo(
    (): BuilderEnv => ({ store, rules, vocabulary, openGuide: setGuide }),
    [store, rules, vocabulary],
  );
  const root = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLDivElement>(null);
  const notice = useStore(store, (s) => s.notice);
  const dirty = useStore(store, (s) => s.dirty);
  const stale = useStore(store, (s) => s.stale);
  const tookOver = useStore(store, (s) => s.tookOver);
  const empty = useStore(store, (s) => s.nodes.length === 0);
  const hasRun = useStore(store, (s) => s.runId !== null);
  const height = hasRun ? HEIGHT_WITH_RUN : HEIGHT;
  useBuilderKeys(store, root, canvas);

  useEffect(() => store.getState().syncServer(pipeline), [store, pipeline]);
  // Leaving the page, even if it is only hidden, forgets what a run said. Edits not saved would
  // be lost if Next drops the hidden page, so leaving says so, with the way back.
  useLayoutEffect(() => {
    const { pipelineId } = store.getState();
    const id = `unsaved-${pipelineId}`;
    toast.dismiss(id);
    return () => {
      const { dirty: unsaved, name, resetRun } = store.getState();
      resetRun();
      if (!unsaved) return;
      toast.warning(`Unsaved changes in ${name}`, {
        id,
        duration: 15_000,
        action: (
          <Link
            href={`/pipelines/${pipelineId}`}
            className="ml-auto text-accent underline"
            onClick={() => toast.dismiss(id)}
          >
            Go back
          </Link>
        ),
      });
    };
  }, [store]);
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  return (
    <BuilderContext value={env}>
      <div ref={root} className="flex min-w-0 flex-1 flex-col">
        <Toolbar slots={slots} />
        {stale && (
          <div className="flex flex-wrap items-center gap-2 bg-warn-soft px-3 py-2 text-13">
            <p role="status" className="min-w-0 flex-1 basis-64">
              This pipeline was changed elsewhere.{" "}
              {dirty
                ? "Your unsaved changes are kept here."
                : "What you undid here can still be redone."}{" "}
              Loading the other version drops that.
            </p>
            <Button
              size="sm"
              onClick={() => {
                store.getState().takeServer();
                canvas.current?.focus();
              }}
            >
              Load the other version
            </Button>
          </div>
        )}
        {tookOver && (
          <p role="status" className="bg-warn-soft px-3 py-2 text-13">
            The version saved elsewhere was loaded.
          </p>
        )}
        <Refused env={env} onRemoved={() => canvas.current?.focus()} />
        <p className="px-3 pt-2 text-xs text-muted lg:hidden">
          Arranging and connecting nodes is more comfortable on a larger screen.
          Connections can also be made from the list below the canvas.
        </p>
        <div className="flex min-w-0 flex-col lg:flex-row">
          <aside
            aria-label="Node palette"
            className={`border-border p-3 max-lg:border-b lg:w-56 lg:shrink-0 lg:overflow-y-auto lg:border-r ${height}`}
          >
            <Palette />
          </aside>
          <div
            ref={canvas}
            tabIndex={-1}
            role="region"
            aria-label="Canvas"
            className={`relative h-[65dvh] min-h-96 min-w-0 lg:flex-1 ${height}`}
          >
            <Canvas />
            {empty && (
              <p className="pointer-events-none absolute inset-x-4 top-1/2 text-center text-13 text-muted">
                Drag nodes from the palette, or press Enter on one
              </p>
            )}
          </div>
          <aside
            aria-label="Selected node"
            className={`border-border p-3 max-lg:border-t lg:w-72 lg:shrink-0 lg:overflow-y-auto lg:border-l ${height}`}
          >
            <SidePanel slots={slots} />
          </aside>
        </div>
        {slots.footer}
      </div>
      {notice && (
        <div className="fixed inset-x-2 bottom-2 z-40 mx-auto flex max-w-xl items-start gap-2 rounded-md border border-danger bg-surface p-2 text-13 shadow-overlay">
          <p role="alert" dir="auto" className="min-w-0 flex-1 wrap-anywhere">
            {notice}
          </p>
          <Button size="sm" onClick={() => store.getState().setNotice(null)}>
            Dismiss
          </Button>
        </div>
      )}
      <StrategyDrawer
        strategy={guide}
        onClose={() => setGuide(null)}
        onSelect={setGuide}
      />
    </BuilderContext>
  );
}
