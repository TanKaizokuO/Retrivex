"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { redirectIfSignedOut } from "@/lib/session";

export type LatestState<T> =
  | { status: "idle"; key: null; id: number }
  | { status: "pending"; key: string; id: number }
  | { status: "done"; key: string; id: number; data: T }
  | { status: "error"; key: string; id: number; error: unknown };

export interface RunOptions<T> {
  /** Debounce: the task starts this much later, unless another call comes first. */
  delay?: number;
  onSuccess?: (data: T) => void;
}

/**
 * One request at a time: only the newest call may set state. A new call, `reset`, or the page
 * going away aborts the one before; an aborted request is neither a result nor an error.
 * `key` names what was asked, so a caller can tell whether an answer is still about what it shows.
 */
export function useLatestRequest<T>() {
  const [state, setState] = useState<LatestState<T>>({
    status: "idle",
    key: null,
    id: 0,
  });
  const sequence = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const busy = useRef(false);

  const cancel = useCallback(() => {
    sequence.current += 1;
    clearTimeout(timer.current);
    controller.current?.abort();
    controller.current = null;
    busy.current = false;
  }, []);

  const reset = useCallback(() => {
    cancel();
    setState({ status: "idle", key: null, id: sequence.current });
  }, [cancel]);

  const run = useCallback(
    (
      key: string,
      task: (signal: AbortSignal) => Promise<T>,
      { delay = 0, onSuccess }: RunOptions<T> = {},
    ) => {
      cancel();
      const id = sequence.current;
      busy.current = true;
      setState({ status: "pending", key, id });
      const start = async () => {
        const mine = new AbortController();
        controller.current = mine;
        try {
          const data = await task(mine.signal);
          if (id !== sequence.current) return;
          busy.current = false;
          setState({ status: "done", key, id, data });
          onSuccess?.(data);
        } catch (error) {
          if (id !== sequence.current || mine.signal.aborted) return;
          busy.current = false;
          if (!redirectIfSignedOut(error)) {
            setState({ status: "error", key, id, error });
          }
        }
      };
      if (delay > 0) timer.current = setTimeout(start, delay);
      else void start();
    },
    [cancel],
  );

  // Leaving drops a request that is out, and keeps an answer that has arrived.
  useEffect(
    () => () => {
      if (busy.current) reset();
    },
    [reset],
  );

  return { ...state, run, reset };
}
