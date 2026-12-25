"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "@/lib/api/client";
import type { Job } from "@/lib/api/types";
import type { FinishedJob } from "@/lib/sse";

/** A queued or running job of this project with one of `kinds`. */
async function findJob(
  projectId: string,
  kinds: readonly string[],
  signal: AbortSignal,
): Promise<Job | null> {
  // Queued first: a job that starts between the two requests is then in the second.
  for (const status of ["queued", "running"] as const) {
    for (const kind of kinds) {
      // Every page: the list holds the jobs of all the user's projects.
      for (let page = 1, more = true; more; page += 1) {
        const { data } = await api.GET("/api/v1/jobs", {
          params: { query: { status, kind, page, per_page: 100 } },
          signal,
        });
        const job = data!.items.find(
          (item) => item.payload.project_id === projectId,
        );
        if (job) return job;
        more = data!.items.length > 0 && page * 100 < data!.total;
      }
    }
  }
  return null;
}

export interface AttachedJob {
  id: string;
  kind: string | null;
  /** What the server said, when the job was named by a 409. */
  note: string | null;
}

/**
 * The job a panel is showing: one that was running when the page was loaded, or one given to
 * `attach` (the answer of a 202, or `details.id` of a 409). Show `job` with `JobProgress` and
 * give `finish` to its `onDone`; `finished` then holds the outcome until `dismiss`.
 */
export function useProjectJob(projectId: string, kinds: readonly string[]) {
  const running = useQuery({
    queryKey: ["project-job", projectId, ...kinds],
    queryFn: ({ signal }) => findJob(projectId, kinds, signal),
    staleTime: 0,
    gcTime: 0,
  });
  const [job, setJob] = useState<AttachedJob | null>(null);
  const [finished, setFinished] = useState<FinishedJob | null>(null);
  const [ended, setEnded] = useState<readonly string[]>([]);

  // Kept once seen: a later answer without it must not end the follow before its last event.
  const found = running.data;
  if (found && !job && !ended.includes(found.id)) {
    setJob({ id: found.id, kind: found.kind, note: null });
    setFinished(null);
  }

  return {
    job,
    finished,
    /** The lookup failed and has not answered since: a run may be going unseen. */
    unknown: !job && found === undefined && running.errorUpdateCount > 0,
    lookAgain: () => void running.refetch(),
    attach(id: string, note: string | null = null) {
      setFinished(null);
      setJob({ id, kind: null, note });
    },
    finish(done: FinishedJob) {
      setEnded((now) => [...now, done.jobId]);
      setJob(null);
      setFinished(done);
    },
    dismiss: () => setFinished(null),
  };
}
