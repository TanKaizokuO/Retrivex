"use client";

import type { ComponentProps } from "react";

import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { $api } from "@/lib/api/client";
import { useJobEvents, type FinishedJob } from "@/lib/sse";
import { cn } from "@/lib/utils";

export type JobProgressProps = ComponentProps<"div"> & {
  jobId: string;
  label: string;
  /** Once per job, when it completes, fails or is cancelled. */
  onDone?: (job: FinishedJob) => void;
};

/** A job's live progress, with a button to cancel it. */
export function JobProgress({
  jobId,
  label,
  onDone,
  className,
  ...props
}: JobProgressProps) {
  const job = useJobEvents(jobId, { onDone });
  const cancel = $api.useMutation("post", "/api/v1/jobs/{job_id}/cancel");
  const unfinished = job.status === "queued" || job.status === "running";
  // With an error on an unfinished job, its state is unknown: show neither it nor Cancel.
  const lost = unfinished && job.error !== null;
  return (
    <div {...props} className={cn("flex min-w-0 flex-col gap-2", className)}>
      <Progress value={job.progress} label={label} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div role="status" className="flex min-w-0 items-center gap-2">
          {!lost && <StatusBadge status={job.status} />}
          <span className="text-xs break-words text-muted">{job.message}</span>
        </div>
        {unfinished && !lost && (
          <Button
            size="sm"
            loading={cancel.isPending}
            onClick={() =>
              cancel.mutate({ params: { path: { job_id: jobId } } })
            }
          >
            Cancel job
          </Button>
        )}
      </div>
      {job.error && (
        <p role="alert" className="break-words text-danger">
          {job.error}
        </p>
      )}
    </div>
  );
}
