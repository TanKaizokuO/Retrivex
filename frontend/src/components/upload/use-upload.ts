"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { ApiError, isAbortError, toApiError } from "@/lib/api/errors";
import type { IngestIssue, IngestResult } from "@/lib/api/types";
import { uploadFiles } from "@/lib/api/upload";
import {
  endpointFor,
  filesOf,
  type UploadSelection,
} from "@/lib/upload-selection";

export type UploadState =
  | { phase: "idle" }
  | { phase: "uploading"; percent: number; files: number }
  | {
      phase: "done";
      stored: number;
      failed: IngestIssue[];
      skipped: IngestIssue[];
    }
  | {
      phase: "error";
      error: ApiError;
      failed: IngestIssue[];
      skipped: IngestIssue[];
    }
  | { phase: "cancelled" };

/** The zip and batch routes list what happened per file, in the answer or in a 422's details. */
function issuesOf(answer: unknown): {
  failed: IngestIssue[];
  skipped: IngestIssue[];
} {
  const { failed, skipped } = (answer ?? {}) as Partial<IngestResult>;
  return {
    failed: Array.isArray(failed) ? failed : [],
    skipped: Array.isArray(skipped) ? skipped : [],
  };
}

/**
 * Sends a selection of `UploadZone`, under a project when there is one, with progress and cancel.
 * Show `state` with `UploadStatus`.
 */
export function useUpload(
  projectId: string | null,
  /** Called with the ids of what was stored. */
  onStored?: (ids: string[]) => void,
) {
  const client = useQueryClient();
  const [state, setState] = useState<UploadState>({ phase: "idle" });
  const abort = useRef<AbortController | null>(null);
  const last = useRef<UploadSelection | null>(null);

  const mutation = useMutation({
    meta: { silent: true },
    mutationFn: ({
      selection,
      signal,
    }: {
      selection: UploadSelection;
      signal: AbortSignal;
    }) => {
      const { path, field, params } = endpointFor(selection, projectId);
      return uploadFiles(path, field as never, filesOf(selection), {
        params: params as never,
        signal,
        onProgress: (percent) =>
          setState((now) =>
            now.phase === "uploading" ? { ...now, percent } : now,
          ),
      }) as Promise<unknown>;
    },
    onSuccess: (answer, { selection }) => {
      const stored =
        selection.kind === "file"
          ? [answer as { id?: string }]
          : ((answer as IngestResult).documents ?? []);
      setState({
        phase: "done",
        stored: stored.length,
        ...issuesOf(answer),
      });
      onStored?.(stored.flatMap((document) => document.id ?? []));
    },
    onError: (error) => {
      if (isAbortError(error)) setState({ phase: "cancelled" });
      else {
        const failure = toApiError(error);
        setState({
          phase: "error",
          error: failure,
          ...issuesOf(failure.details),
        });
      }
    },
    // Also after a failure or a cancel: the server may have stored files already.
    onSettled: () => {
      abort.current = null;
      return client.invalidateQueries({
        predicate: (query) =>
          /^\/api\/v1\/(projects|documents)/.test(String(query.queryKey[1])),
      });
    },
  });

  const start = (selection: UploadSelection) => {
    if (abort.current) return; // one at a time
    abort.current = new AbortController();
    last.current = selection;
    setState({
      phase: "uploading",
      percent: 0,
      files: filesOf(selection).length,
    });
    mutation.mutate({ selection, signal: abort.current.signal });
  };

  return {
    state,
    start,
    cancel: () => abort.current?.abort(),
    /** Sends the same selection again. */
    retry: () => {
      if (last.current) start(last.current);
    },
    reset: () => {
      if (!abort.current) setState({ phase: "idle" });
    },
  };
}
