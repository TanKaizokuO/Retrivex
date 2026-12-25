"use client";

import {
  CircleAlert,
  CircleCheck,
  CircleHelp,
  TriangleAlert,
} from "lucide-react";
import { Popover } from "radix-ui";
import { useEffect, useEffectEvent, useRef, useState } from "react";
import { useStore } from "zustand";

import { useBuilder } from "@/components/builder/context";
import { nodeTitles } from "@/components/builder/node-info";
import {
  contentOf,
  type BuilderState,
  type Report,
} from "@/components/builder/store";
import { isProcessing, useDocuments } from "@/components/project/file-list";
import { Button } from "@/components/ui/button";
import { useCloseOnHide } from "@/components/ui/overlay";
import { api, toApiError } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import { isRunning } from "@/lib/run-state";
import { useLatestRequest } from "@/lib/use-latest-request";
import { useRunRecord } from "@/lib/use-pipeline-run";
import { cn } from "@/lib/utils";

type Issue = Report["errors"][number];

export const CHECK_DELAY = 300;

/** The entry that stands for the findings the server did not list. */
const REST = "findings_left_out";

/** "2 errors", or "20+ errors" when not all are listed. */
function count(issues: Issue[], word: string): string {
  const listed = issues.filter((issue) => issue.code !== REST).length;
  const more = listed < issues.length;
  return `${listed}${more ? "+" : ""} ${word}${listed === 1 && !more ? "" : "s"}`;
}

/** What the server's check reads of a pipeline, as one string: not where its nodes are drawn. */
export function checkedBody(state: BuilderState): string {
  const { nodes, edges, settings } = contentOf(state);
  return JSON.stringify({
    nodes: nodes.map((node) => ({ ...node, position: undefined })),
    edges,
    settings,
    project_id: state.projectId,
  });
}

/**
 * A document that finishes processing changes what the check would find, not the graph: the
 * newest page of the project's documents is watched while one is being processed.
 */
function useCheckAfterProcessing() {
  const { store } = useBuilder();
  const projectId = useStore(store, (s) => s.projectId);
  const documents = useDocuments(projectId ?? "", 1, projectId !== null);
  const processing = isProcessing(documents.data?.items);
  const was = useRef(false);
  useEffect(() => {
    if (was.current && !processing) store.getState().checkAgain();
    was.current = processing;
  }, [store, processing]);
}

/** Green, yellow or red from the server's check, made shortly after the graph changes. */
export function HealthBadge() {
  const { store, rules } = useBuilder();
  const asked = useStore(store, checkedBody);
  const request = useLatestRequest<Report>();
  const [open, setOpen] = useState(false);
  useCloseOnHide(open, () => setOpen(false));
  useCheckAfterProcessing();

  const check = useEffectEvent((key: string) => {
    request.run(
      key,
      async (signal) => {
        const { data } = await api.POST("/api/v1/pipelines/validate", {
          body: JSON.parse(key) as components["schemas"]["ValidateRequest"],
          signal,
        });
        return data!;
      },
      { delay: CHECK_DELAY },
    );
  });
  // "Check again", here or on the cost, asks once more about the same graph.
  const again = useStore(store, (s) => s.checks);
  // A run that ended may have changed the project's stored chunks.
  const { data: run } = useRunRecord();
  const ended = run && !isRunning(run.status) ? run.id : null;
  useEffect(() => check(asked), [asked, again, ended]);

  const report =
    request.status === "done" && request.key === asked ? request.data : null;
  const failed = request.status === "error" && request.key === asked;
  const failure = request.status === "error" ? request.error : null;
  useEffect(() => {
    // An older answer stays on the nodes until the next one, but not after a failed check.
    if (report) store.getState().setReport(report);
    else if (failed) store.getState().setReport(null, failure);
  }, [store, report, failed, failure]);

  const titles = useStore(store, (s) =>
    [...nodeTitles(s.nodes, rules)].map((e) => e.join("\n")).join("\r"),
  );
  const title = new Map(
    titles.split("\r").map((line) => line.split("\n") as [string, string]),
  );

  const [Icon, label, tone] = failed
    ? [CircleHelp, "Could not check", "text-muted"]
    : !report
      ? [CircleHelp, "Checking", "text-muted"]
      : report.health === "red"
        ? [CircleAlert, count(report.errors, "error"), "text-danger"]
        : report.health === "yellow"
          ? [TriangleAlert, count(report.warnings, "warning"), "text-warn"]
          : [CircleCheck, "Ready", "text-ok"];

  const list = (heading: string, issues: Issue[], colour: string) =>
    issues.length === 0 ? null : (
      <section aria-label={heading} className="flex flex-col gap-1">
        <h3 className={cn("text-xs font-semibold", colour)}>{heading}</h3>
        <ul className="flex flex-col">
          {issues.map((issue, at) => {
            const node = issue.node_id;
            const where = node ? title.get(node) : undefined;
            const text = `${where ? `${where}: ` : ""}${issue.message}`;
            return (
              <li key={at} dir="auto" className="text-13 wrap-anywhere">
                {where ? (
                  <button
                    type="button"
                    className="w-full cursor-pointer rounded-sm px-1 py-0.5 text-left hover:bg-sunken"
                    onClick={() => {
                      store.getState().select(node!);
                      setOpen(false);
                    }}
                  >
                    {text}
                  </button>
                ) : (
                  <span className="block px-1 py-0.5">{text}</span>
                )}
              </li>
            );
          })}
        </ul>
      </section>
    );

  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <Popover.Trigger asChild>
        <Button size="sm" aria-label={`Pipeline check: ${label}`}>
          <Icon aria-hidden className={cn("size-4", tone)} />
          {label}
        </Button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          align="start"
          sideOffset={4}
          collisionPadding={8}
          aria-label="Pipeline check"
          className="z-50 flex max-h-[60dvh] w-80 max-w-[calc(100vw-1rem)] flex-col gap-2 overflow-y-auto rounded-md border border-border bg-surface p-3 shadow-overlay"
        >
          {failed ? (
            <>
              <p className="text-13">{toApiError(request.error).message}</p>
              <Button size="sm" onClick={() => store.getState().checkAgain()}>
                Check again
              </Button>
            </>
          ) : !report ? (
            <p className="text-13">Checking the pipeline.</p>
          ) : report.errors.length + report.warnings.length === 0 ? (
            <p className="text-13">No errors and no warnings.</p>
          ) : (
            <>
              {list("Errors", report.errors, "text-danger")}
              {list("Warnings", report.warnings, "text-warn")}
            </>
          )}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}
