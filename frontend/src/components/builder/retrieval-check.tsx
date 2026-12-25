"use client";

import { useMutation } from "@tanstack/react-query";

import { JobProgress } from "@/components/job-progress";
import { Facts } from "@/components/project/facts";
import { LookupFailed } from "@/components/project/lookup-failed";
import { Refusal } from "@/components/project/refusal";
import { useProjectJob } from "@/components/project/use-project-job";
import { ProviderBadge } from "@/components/provider-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { api, toApiError } from "@/lib/api/client";
import { isValidationRunResult } from "@/lib/api/job-results";
import { formatPercent } from "@/lib/format";
import type { FinishedJob } from "@/lib/sse";

const KINDS = ["project.validate"] as const;

function Outcome({ job }: { job: FinishedJob }) {
  if (job.status !== "completed") {
    return (
      <p role="alert" className="text-13 wrap-anywhere text-danger">
        {job.status === "cancelled"
          ? "The check was cancelled."
          : (job.error ?? "The check failed.")}
      </p>
    );
  }
  const result = job.result;
  if (!isValidationRunResult(result)) {
    return (
      <p role="alert" className="text-13 text-danger">
        The check finished, but its result could not be read.
      </p>
    );
  }
  if (result.status !== "ok") {
    return (
      <p role="status" className="text-13 wrap-anywhere text-warn">
        {result.status === "insufficient_data"
          ? "Not enough to test: "
          : "The check could not be made: "}
        {result.message ?? "the server gave no reason"}
      </p>
    );
  }
  return (
    <div role="status" className="flex flex-col gap-1">
      <p className="flex flex-wrap items-center gap-2 text-13">
        <Badge tone="neutral">Grade {result.grade ?? "Not available"}</Badge>
        {result.embedding_provider && (
          <ProviderBadge provider={result.embedding_provider} />
        )}
      </p>
      <Facts
        items={[
          [
            "Source found in the top 5",
            result.hit_rate_at_5 === null
              ? "Not available"
              : formatPercent(result.hit_rate_at_5),
          ],
          ["Mean reciprocal rank", result.mrr?.toFixed(2) ?? "Not available"],
          [
            "Questions tried",
            result.tests_failed
              ? `${result.tests_run}, and ${result.tests_failed} failed`
              : String(result.tests_run),
          ],
        ]}
      />
    </div>
  );
}

/** The server's self-test of the project's stored chunks. It does not read the canvas. */
export function RetrievalCheck({ projectId }: { projectId: string }) {
  const run = useProjectJob(projectId, KINDS);
  const start = useMutation({
    meta: { silent: true },
    // The last check's outcome goes: what this one says, a refusal too, takes its place.
    onMutate: () => run.dismiss(),
    mutationFn: async () => {
      const { data } = await api.POST(
        "/api/v1/projects/{project_id}/validate",
        { params: { path: { project_id: projectId } } },
      );
      return data!.job_id;
    },
    onSuccess: (id) => run.attach(id),
    onError: (error) => {
      const failure = toApiError(error);
      const busy = (failure.details as { id?: unknown } | null)?.id;
      if (failure.status === 409 && typeof busy === "string") {
        run.attach(busy, failure.message);
      }
    },
  });
  const refused = start.isError && !run.job;

  return (
    <section
      aria-label="Project retrieval check"
      className="flex min-w-0 flex-col gap-2"
    >
      <h3 className="text-13 font-semibold">
        Project retrieval check (hybrid, top 5)
      </h3>
      <p className="text-xs text-muted">
        Makes test questions from the project&apos;s documents and looks for
        their source. It reads the stored chunks, not the settings on the
        canvas.
      </p>
      <Button
        size="sm"
        className="self-start"
        loading={start.isPending}
        disabled={Boolean(run.job) || run.unknown}
        onClick={() => start.mutate()}
      >
        Run check
      </Button>
      {run.unknown && <LookupFailed onRetry={run.lookAgain} />}
      {refused && <Refusal error={toApiError(start.error)} />}
      {run.job && (
        <>
          {run.job.note && <p className="text-13">{run.job.note}</p>}
          <JobProgress
            key={run.job.id}
            jobId={run.job.id}
            label="Retrieval check"
            onDone={run.finish}
          />
        </>
      )}
      {run.finished && <Outcome job={run.finished} />}
    </section>
  );
}
