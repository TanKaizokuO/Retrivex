"use client";

import { useEffect, useRef, useState } from "react";

import { api } from "@/lib/api/client";
import { toApiError } from "@/lib/api/errors";
import type { JobStatus } from "@/lib/api/types";
import { redirectIfSignedOut } from "@/lib/session";

export interface JobEvents {
  status: "idle" | JobStatus;
  /** 0 to 100. */
  progress: number;
  message: string | null;
  /** Why the job failed, or why its progress can no longer be followed. */
  error: string | null;
  /** Untyped in the contract; only a completed job has one. */
  result: Record<string, unknown> | null;
  /** Whether the event stream is open. */
  connected: boolean;
}

export interface FinishedJob {
  jobId: string;
  status: JobStatus;
  result: Record<string, unknown> | null;
  error: string | null;
}

type Snapshot = Partial<
  Pick<JobEvents, "progress" | "message" | "error" | "result">
> & { status?: JobStatus };

const TERMINAL = ["completed", "failed", "cancelled"] as const;
const CLOSED = 2; // EventSource.CLOSED
export const RECONNECT_MS = 2000;
const MAX_RECONNECTS = 5;
const LOST = "Live updates stopped. Reload the page to see the latest state.";

const IDLE: JobEvents = {
  status: "idle",
  progress: 0,
  message: null,
  error: null,
  result: null,
  connected: false,
};

function initial(jobId: string | null): JobEvents {
  return jobId ? { ...IDLE, status: "queued" } : IDLE;
}

/** The known fields of an event or a job row, leaving out what it does not say. */
function snapshot(data: Snapshot): Partial<JobEvents> {
  const { status, progress, message, error, result } = data;
  const known = { status, progress, message, error, result };
  return Object.fromEntries(
    Object.entries(known).filter(([, value]) => value !== undefined),
  );
}

function parse(event: Event): Snapshot | null {
  try {
    return JSON.parse((event as MessageEvent<string>).data) as Snapshot;
  } catch {
    return null;
  }
}

/**
 * Follows `GET /jobs/{id}/events`. `onDone` is called once per job, when it completes, fails or
 * is cancelled, even if the effect runs again (React keeps hidden pages and re-runs effects).
 */
export function useJobEvents(
  jobId: string | null,
  options: { onDone?: (job: FinishedJob) => void } = {},
): JobEvents {
  const [state, setState] = useState<{ jobId: string | null } & JobEvents>({
    jobId: null,
    ...IDLE,
  });
  const onDone = useRef(options.onDone);
  const reported = useRef(new Set<string>());
  useEffect(() => {
    onDone.current = options.onDone;
  });

  useEffect(() => {
    if (!jobId) return;
    let source: EventSource | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;
    let failures = 0;
    const controller = new AbortController();

    const apply = (patch: Partial<JobEvents>) => {
      setState((previous) => ({
        ...(previous.jobId === jobId ? previous : initial(jobId)),
        jobId,
        ...patch,
      }));
    };
    const close = () => {
      source?.close();
      source = null;
    };
    const finish = (status: JobStatus, data: Snapshot) => {
      // Without the close, EventSource reconnects and replays the final event forever.
      close();
      apply({ ...snapshot(data), status, connected: false });
      if (reported.current.has(jobId)) return;
      reported.current.add(jobId);
      onDone.current?.({
        jobId,
        status,
        result: data.result ?? null,
        error: data.error ?? null,
      });
    };
    const reconnect = (reason: string) => {
      failures += 1;
      if (failures > MAX_RECONNECTS) apply({ error: reason });
      else timer = setTimeout(open, RECONNECT_MS);
    };
    // The stream was refused. EventSource does not say why, so ask for the job itself.
    const recover = async () => {
      try {
        const { data: job } = await api.GET("/api/v1/jobs/{job_id}", {
          params: { path: { job_id: jobId } },
          signal: controller.signal,
        });
        if (stopped || !job) return;
        if ((TERMINAL as readonly string[]).includes(job.status)) {
          finish(job.status, job);
        } else {
          apply(snapshot(job));
          reconnect(LOST);
        }
      } catch (error) {
        if (stopped) return;
        const failure = toApiError(error);
        redirectIfSignedOut(failure);
        const passing =
          failure.code === "NETWORK" ||
          [502, 503, 504].includes(failure.status);
        if (passing) reconnect(failure.message);
        else apply({ error: failure.message });
      }
    };
    function open() {
      const stream = new EventSource(
        `/api/v1/jobs/${encodeURIComponent(jobId!)}/events`,
      );
      source = stream;
      stream.onopen = () => apply({ connected: true, error: null });
      stream.addEventListener("progress", (event) => {
        const data = parse(event);
        if (!data) return;
        failures = 0;
        apply({ ...snapshot(data), connected: true });
      });
      for (const status of TERMINAL) {
        stream.addEventListener(status, (event) => {
          finish(status, parse(event) ?? {});
        });
      }
      stream.onerror = () => {
        apply({ connected: false });
        if (stream.readyState === CLOSED) {
          close();
          void recover();
        }
      };
    }
    open();

    return () => {
      stopped = true;
      close();
      clearTimeout(timer);
      controller.abort();
    };
  }, [jobId]);

  if (state.jobId !== jobId) return initial(jobId);
  const { status, progress, message, error, result, connected } = state;
  return { status, progress, message, error, result, connected };
}
