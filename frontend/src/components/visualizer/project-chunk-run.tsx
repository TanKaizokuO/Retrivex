"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { JobProgress } from "@/components/job-progress";
import { LookupFailed } from "@/components/project/lookup-failed";
import { useProjectJob } from "@/components/project/use-project-job";
import { useRefreshProjects } from "@/components/projects/use-project-actions";
import { ProviderBadge } from "@/components/provider-badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { toast } from "@/components/ui/toast";
import { $api, api, toApiError } from "@/lib/api/client";
import { isChunkRunResult } from "@/lib/api/job-results";
import type { components } from "@/lib/api/schema";
import type { ChunkSettings } from "@/lib/chunk-config";
import { formatMs } from "@/lib/format";
import type { FinishedJob } from "@/lib/sse";

const KINDS = ["project.chunk"] as const;

const count = (n: number) =>
  `${n.toLocaleString("en-US")} ${n === 1 ? "chunk" : "chunks"}`;

function Outcome({ job }: { job: FinishedJob }) {
  const result = isChunkRunResult(job.result) ? job.result : null;
  const problems = result
    ? result.files.filter(
        (f) =>
          (f.status !== "done" && f.status !== "skipped") || f.context_failures,
      )
    : [];
  if (job.status !== "completed") {
    return (
      <p role="alert" className="wrap-anywhere text-danger">
        {job.status === "cancelled"
          ? "Chunking was cancelled."
          : `Chunking failed. ${job.error ?? ""}`}
      </p>
    );
  }
  return (
    <div role="status" className="flex min-w-0 flex-col gap-1">
      <p className="flex flex-wrap items-center gap-2">
        {result
          ? `The project run made ${count(result.total_chunks)}.`
          : "The project run finished."}
        {result ? <ProviderBadge provider={result.provider} /> : null}
      </p>
      {problems.slice(0, 5).map((file, index) => (
        <p key={index} className="wrap-anywhere text-warn">
          {file.filename}: {file.error ?? "finished with problems"}
        </p>
      ))}
      {problems.length > 5 ? (
        <p className="text-warn">
          And {problems.length - 5} more files with problems.
        </p>
      ) : null}
      {result && result.embedding.failed > 0 ? (
        <p className="text-warn">
          {count(result.embedding.failed)} could not be embedded.
        </p>
      ) : null}
    </div>
  );
}

/** How long the job ran by its own record, or null. Not the time this page waited. */
async function jobTime(jobId: string): Promise<number | null> {
  try {
    const { data } = await api.GET("/api/v1/jobs/{job_id}", {
      params: { path: { job_id: jobId } },
    });
    const { started_at, finished_at } = data!;
    return started_at && finished_at
      ? Date.parse(finished_at) - Date.parse(started_at)
      : null;
  } catch {
    return null;
  }
}

export interface ProjectChunkRunProps {
  projectId: string;
  config: ChunkSettings;
  valid: boolean;
  /** A run ended: what is stored may have changed. */
  onFinished: () => void;
}

/**
 * For a document too long to preview: chunk its whole project, after asking, and follow the job.
 */
export function ProjectChunkRun({
  projectId,
  config,
  valid,
  onFinished,
}: ProjectChunkRunProps) {
  const client = useQueryClient();
  const refresh = useRefreshProjects();
  const run = useProjectJob(projectId, KINDS);
  const start = $api.useMutation(
    "post",
    "/api/v1/projects/{project_id}/chunk",
    {
      meta: { silent: true },
    },
  );
  const [confirming, setConfirming] = useState(false);
  // The job this page started, to say when it has ended.
  const started = useRef<string | null>(null);

  const send = async () => {
    try {
      const accepted = await start.mutateAsync({
        params: { path: { project_id: projectId } },
        body: {
          // The API fills in the settings that are not sent.
          config: config as components["schemas"]["ChunkConfig"],
          force: false,
        },
      });
      started.current = accepted.job_id;
      run.attach(accepted.job_id);
    } catch (error) {
      const failure = toApiError(error);
      // Already running (another tab, a pipeline run): follow that job instead.
      if (failure.status === 409 && typeof failure.details.id === "string") {
        run.attach(failure.details.id, failure.message);
      } else {
        throw failure;
      }
    }
  };

  const done = (job: FinishedJob) => {
    run.finish(job);
    void client.invalidateQueries({
      predicate: (query) =>
        String(query.queryKey[1]).startsWith("/api/v1/documents"),
    });
    void refresh();
    onFinished();
    if (
      started.current === job.jobId &&
      job.status === "completed" &&
      isChunkRunResult(job.result)
    ) {
      const made = `Project chunked: ${count(job.result.total_chunks)}`;
      void jobTime(job.jobId).then((ms) =>
        toast.success(ms === null ? made : `${made} in ${formatMs(ms)}`),
      );
    }
  };

  return (
    <div className="flex min-w-0 flex-col gap-2 text-13">
      <Button
        variant="primary"
        className="self-start"
        disabled={!valid || Boolean(run.job) || run.unknown}
        onClick={() => setConfirming(true)}
      >
        Run chunking
      </Button>
      {run.unknown ? <LookupFailed onRetry={run.lookAgain} /> : null}
      {run.job ? (
        <div className="flex min-w-0 flex-col gap-1">
          {run.job.note ? (
            <p className="wrap-anywhere">{run.job.note}.</p>
          ) : null}
          <JobProgress
            key={run.job.id}
            jobId={run.job.id}
            label={run.job.note ? "Running job" : "Chunking the project"}
            onDone={done}
          />
        </div>
      ) : null}
      {run.finished ? <Outcome job={run.finished} /> : null}
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Chunk the whole project?"
        body="This document is too long for a preview. This run re-chunks and embeds every document in the project with these settings, and replaces their chunks."
        confirmLabel="Chunk the project"
        onConfirm={send}
      />
    </div>
  );
}
