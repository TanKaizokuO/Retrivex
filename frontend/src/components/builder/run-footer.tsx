"use client";

import { useMutation } from "@tanstack/react-query";
import { useStore } from "zustand";

import { useBuilder } from "@/components/builder/context";
import { nodeTitles, STUB_MODEL } from "@/components/builder/node-info";
import { Facts } from "@/components/project/facts";
import { ProviderBadge } from "@/components/provider-badge";
import { ErrorState, LoadingState } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { toast } from "@/components/ui/toast";
import { api, toApiError } from "@/lib/api/client";
import { formatCount, formatUsd } from "@/lib/format";
import { isRunning, type Run } from "@/lib/run-state";
import { usePipelineRun } from "@/lib/use-pipeline-run";

const WORDS: Record<Run["status"], string> = {
  pending: "Waiting",
  running: "Running",
  completed: "Completed",
  failed: "Failed",
  cancelled: "Cancelled",
};

/** A figure added up over every node of a type; null when one of them does not say it. */
function total(run: Run, type: string, key: string): number | null {
  const nodes = Object.values(run.node_states).filter((n) => n.type === type);
  let sum = 0;
  for (const node of nodes) {
    const value = node.output?.[key];
    if (typeof value !== "number") return null;
    sum += value;
  }
  return nodes.length > 0 ? sum : null;
}

function counts(run: Run) {
  // A pipeline has one chunker; it may have several embedders, each with its own vectors.
  const chunks = total(run, "chunker", "chunks");
  const all = total(run, "embedder", "chunks");
  const fresh = total(run, "embedder", "embedded_now");
  return {
    chunks,
    embedded: fresh,
    cached: all === null || fresh === null ? null : all - fresh,
  };
}

/** A node that did less than asked must not pass for a success. */
function partialNotes(run: Run, names: ReadonlyMap<string, string>): string[] {
  return Object.entries(run.node_states).flatMap(([id, node]) => {
    const output = node.output ?? {};
    if (output.status !== "partial") return [];
    const notes = Array.isArray(output.notes) ? (output.notes as string[]) : [];
    const name = names.get(id) ?? id;
    return notes.length
      ? notes.map((note) => `${name}: ${note}`)
      : [`${name}: done only in part`];
  });
}

function Result({ run }: { run: Run }) {
  const { store, rules } = useBuilder();
  const dirty = useStore(store, (s) => s.dirty);
  const version = useStore(store, (s) => s.version);
  const moved =
    version !== undefined && run.version != null && run.version !== version;
  const names = nodeTitles(store.getState().nodes, rules);
  const answers = run.output?.answers ?? [];
  const notes = [
    ...new Set([...partialNotes(run, names), ...(run.output?.notes ?? [])]),
  ];
  const partial =
    run.status === "completed" &&
    (notes.length > 0 ||
      run.output?.status === "partial" ||
      answers.some((a) => a.status !== "ok"));
  const { chunks, embedded, cached } = counts(run);
  const count = (value: number | null) =>
    value === null ? "Not available" : formatCount(value);

  return (
    <>
      <p role="status" className="flex flex-wrap items-center gap-2 text-13">
        <Badge
          tone={
            partial || run.status === "cancelled"
              ? "warn"
              : run.status === "completed"
                ? "ok"
                : run.status === "failed"
                  ? "danger"
                  : "info"
          }
        >
          {partial ? "Completed in part" : WORDS[run.status]}
        </Badge>
        <span className="text-muted">
          {isRunning(run.status) ? "Running" : "Results are from"} version{" "}
          {run.version ?? "Not available"}
          {moved ? `; the pipeline is now version ${version}` : ""}
          {dirty ? "; changes made here since are not in them" : ""}.
        </span>
      </p>
      {run.error && run.error !== WORDS[run.status] && (
        <p dir="auto" className="text-13 wrap-anywhere text-danger">
          {run.error}
        </p>
      )}
      {notes.length > 0 && (
        <ul aria-label="Notes of the run" className="text-13 text-warn">
          {notes.map((note) => (
            <li key={note} dir="auto" className="wrap-anywhere">
              {note}
            </li>
          ))}
        </ul>
      )}
      <div className="[&>dl]:flex-row [&>dl]:flex-wrap [&>dl]:gap-x-5">
        <Facts
          items={[
            [
              "Question",
              <span key="q" dir="auto" className="wrap-anywhere">
                {run.query}
              </span>,
            ],
            ["Chunks", count(chunks)],
            ["Embedded", count(embedded)],
            ["Skipped (cached)", count(cached)],
            [
              "Cost",
              isRunning(run.status)
                ? "Not available"
                : formatUsd(run.total_cost_usd),
            ],
          ]}
        />
      </div>
      {answers.map((answer) => (
        <section
          key={answer.node_id}
          aria-label="Answer"
          className="flex flex-col gap-1"
        >
          <h3 className="flex flex-wrap items-center gap-2 text-13 font-semibold">
            Answer
            {answers.length > 1 && (
              <span dir="auto">
                of {names.get(answer.node_id) ?? answer.node_id}
              </span>
            )}
            {answer.status !== "ok" && (
              <Badge tone="warn">
                {answer.status === "partial" ? "Partial" : "Not written"}
              </Badge>
            )}
            {answer.provider && (
              <ProviderBadge provider={answer.provider} stub={STUB_MODEL} />
            )}
          </h3>
          {answer.text ? (
            <p
              dir="auto"
              className="max-h-64 overflow-y-auto text-13 whitespace-pre-wrap wrap-anywhere"
              tabIndex={0}
            >
              {answer.text}
            </p>
          ) : (
            <p className="text-13 text-muted">There is no answer text.</p>
          )}
          {answer.notes?.map((note, at) => (
            <p key={at} dir="auto" className="text-13 wrap-anywhere text-warn">
              {note}
            </p>
          ))}
          <p className="text-xs text-muted">
            {answer.citations.length === 1
              ? "1 citation"
              : `${answer.citations.length} citations`}
          </p>
        </section>
      ))}
    </>
  );
}

/** Below the canvas: the run being followed, from its record. */
export function RunFooter() {
  const { store } = useBuilder();
  const runId = useStore(store, (s) => s.runId);
  const { record, job } = usePipelineRun();
  const cancel = useMutation({
    meta: { silent: true },
    mutationFn: async (jobId: string) => {
      await api.POST("/api/v1/jobs/{job_id}/cancel", {
        params: { path: { job_id: jobId } },
      });
    },
    onSuccess: () => record.refetch(),
    onError: (error) => toast.error(toApiError(error)),
  });
  if (runId === null) return null;
  const run = record.data;
  return (
    <section
      aria-label="Run"
      className="flex min-w-0 flex-col gap-2 border-t border-border p-3 lg:h-56 lg:overflow-y-auto"
    >
      <h2 className="text-13 font-semibold">Last run</h2>
      {!run ? (
        record.isError ? (
          <ErrorState
            error={record.error}
            onRetry={() => void record.refetch()}
          />
        ) : (
          <LoadingState label="Loading the run" />
        )
      ) : (
        <>
          {isRunning(run.status) && (
            <div className="flex flex-wrap items-center gap-2">
              <Progress
                className="flex-1 basis-48"
                value={job.progress}
                label={job.message ?? "Waiting to start"}
              />
              {run.job_id && (
                <Button
                  size="sm"
                  loading={cancel.isPending}
                  onClick={() => cancel.mutate(run.job_id!)}
                >
                  Cancel run
                </Button>
              )}
            </div>
          )}
          <Result run={run} />
        </>
      )}
    </section>
  );
}
