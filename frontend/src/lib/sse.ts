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
  /** Why the job failed, or why its progress cannot be followed at the moment. */
  error: string | null;
  /** Untyped in the contract; only a completed job has one. */
  result: Record<string, unknown> | null;
  /** Whether the event stream is open; false for a polled job. */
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
/** The first wait before trying again; it doubles with each failure. */
export const RECONNECT_MS = 2000;
export const MAX_RECONNECT_MS = 30_000;
export const POLL_MS = 3000;
/**
 * A browser allows six HTTP/1.1 connections per origin, shared by all tabs, and each event stream
 * holds one. This limit is per tab: enough tabs can still use up all six, which HTTP/2 at the
 * reverse proxy in production removes.
 */
export const MAX_STREAMS = 2;
const INTERRUPTED = "Live updates stopped. Trying again.";
/** Answers that will not change by asking again. */
const FINAL_REFUSALS = [401, 403, 404];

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

type Listener = (patch: Partial<JobEvents>, done: FinishedJob | null) => void;

/** The one follower of a job, shared by every hook that asks about it. */
interface Follower {
  listen(listener: Listener): () => void;
  /** Takes a stream slot; only for a follower that has been waiting for one. */
  stream(): void;
}

const followers = new Map<string, Follower>();
const streaming = new Set<Follower>();
/** Polling until a stream slot frees; the longest waiting comes first. */
const waiting = new Set<Follower>();

function fillSlots() {
  for (const follower of waiting) {
    if (streaming.size >= MAX_STREAMS) return;
    follower.stream();
  }
}

/**
 * Follows one job until it ends or nobody is listening: over its event stream while a slot is
 * free, else by asking for the job every few seconds (not while the tab is hidden). A failure is
 * never the end unless the answer cannot change; the wait doubles, up to half a minute, and ends
 * at once when the browser comes back online or the tab is shown.
 */
function createFollower(jobId: string): Follower {
  const listeners = new Set<Listener>();
  let known: Partial<JobEvents> = { connected: false };
  let done: FinishedJob | null = null;
  let source: EventSource | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let request: AbortController | null = null;
  let failures = 0;
  let over = false;

  const apply = (patch: Partial<JobEvents>) => {
    known = { ...known, ...patch };
    // Live, so that a hook which leaves meanwhile is not called.
    for (const listener of listeners) listener(patch, done);
  };
  const close = () => {
    source?.close();
    source = null;
  };
  /** Stops the stream, the timer and a request on its way. */
  const halt = () => {
    close();
    clearTimeout(timer);
    request?.abort();
    request = null;
  };
  const end = () => {
    over = true;
    halt();
    waiting.delete(follower);
    // Later, so that hooks leaving together do not open streams only to close them.
    if (streaming.delete(follower)) queueMicrotask(fillSlots);
  };
  const finish = (status: JobStatus, data: Snapshot) => {
    // Without the close, EventSource reconnects and replays the final event forever.
    end();
    done = {
      jobId,
      status,
      result: data.result ?? null,
      error: data.error ?? null,
    };
    apply({ ...snapshot(data), status, connected: false });
  };

  /** Does what comes next: open the stream again, or ask for the job. */
  const wake = () => {
    clearTimeout(timer);
    if (over || source || request) return;
    if (streaming.has(follower)) open();
    else if (document.visibilityState !== "hidden") void ask();
  };
  const later = (milliseconds: number) => {
    clearTimeout(timer);
    timer = setTimeout(wake, milliseconds);
  };
  const retry = (retryAfter: number | null = null) => {
    failures += 1;
    const backoff = Math.min(
      RECONNECT_MS * 2 ** (failures - 1),
      MAX_RECONNECT_MS,
    );
    later(Math.max(backoff, (retryAfter ?? 0) * 1000));
  };

  const failed = (error: unknown) => {
    const failure = toApiError(error);
    redirectIfSignedOut(failure);
    if (FINAL_REFUSALS.includes(failure.status)) {
      end();
      apply({ error: failure.message, connected: false });
    } else {
      apply({ error: failure.message });
      retry(failure.retryAfter);
    }
  };

  // Polls the job, and finds out why a stream was refused: EventSource does not say.
  const ask = async () => {
    const controller = new AbortController();
    request = controller;
    let answer;
    try {
      answer = await api.GET("/api/v1/jobs/{job_id}", {
        params: { path: { job_id: jobId } },
        signal: controller.signal,
      });
    } catch (error) {
      if (!controller.signal.aborted) {
        request = null;
        failed(error);
      }
      return;
    }
    if (controller.signal.aborted) return;
    request = null;
    const job = answer.data;
    if (!job) retry();
    else if ((TERMINAL as readonly string[]).includes(job.status)) {
      finish(job.status, job);
    } else if (waiting.has(follower)) {
      failures = 0;
      apply(snapshot(job));
      later(POLL_MS);
    } else {
      apply({ ...snapshot(job), error: INTERRUPTED });
      retry();
    }
  };

  function open() {
    const stream = new EventSource(
      `/api/v1/jobs/${encodeURIComponent(jobId)}/events`,
    );
    source = stream;
    stream.onopen = () => {
      failures = 0;
      apply({ connected: true, error: null });
    };
    stream.addEventListener("progress", (event) => {
      const data = parse(event);
      if (!data || source !== stream) return;
      failures = 0;
      apply({ ...snapshot(data), connected: true });
    });
    for (const status of TERMINAL) {
      stream.addEventListener(status, (event) => {
        if (source === stream) finish(status, parse(event) ?? {});
      });
    }
    stream.onerror = () => {
      if (source !== stream) return;
      // Otherwise the connection dropped and EventSource is reconnecting by itself.
      const refused = stream.readyState === CLOSED;
      if (refused) close();
      apply({ connected: false });
      if (refused) void ask();
    };
  }

  const onVisibility = () => {
    if (document.visibilityState !== "hidden") wake();
  };
  const destroy = () => {
    end();
    followers.delete(jobId);
    window.removeEventListener("online", wake);
    document.removeEventListener("visibilitychange", onVisibility);
  };

  const follower: Follower = {
    listen(listener) {
      listeners.add(listener);
      listener(known, done);
      return () => {
        listeners.delete(listener);
        if (listeners.size === 0) destroy();
      };
    },
    stream() {
      waiting.delete(follower);
      streaming.add(follower);
      halt();
      failures = 0;
      open();
    },
  };

  window.addEventListener("online", wake);
  document.addEventListener("visibilitychange", onVisibility);
  if (streaming.size < MAX_STREAMS) follower.stream();
  else {
    waiting.add(follower);
    wake();
  }
  return follower;
}

function follow(jobId: string, listener: Listener): () => void {
  let follower = followers.get(jobId);
  if (!follower) {
    follower = createFollower(jobId);
    followers.set(jobId, follower);
  }
  return follower.listen(listener);
}

/**
 * Follows a job: over `GET /jobs/{id}/events` for up to `MAX_STREAMS` jobs at a time, else by
 * polling `GET /jobs/{id}` (`connected` is then false). `onDone` is called once per job, when it
 * completes, fails or is cancelled, even if the effect runs again (React keeps hidden pages and
 * re-runs effects).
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
    return follow(jobId, (patch, done) => {
      setState((previous) => ({
        ...(previous.jobId === jobId ? previous : initial(jobId)),
        jobId,
        ...patch,
      }));
      if (done && !reported.current.has(jobId)) {
        reported.current.add(jobId);
        onDone.current?.(done);
      }
    });
  }, [jobId]);

  if (state.jobId !== jobId) return initial(jobId);
  const { status, progress, message, error, result, connected } = state;
  return { status, progress, message, error, result, connected };
}
