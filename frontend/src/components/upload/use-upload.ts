"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { api } from "@/lib/api/client";
import { ApiError, isAbortError, toApiError } from "@/lib/api/errors";
import type { IngestIssue, IngestResult } from "@/lib/api/types";
import { uploadFiles } from "@/lib/api/upload";
import {
  endpointFor,
  filesOf,
  type UploadSelection,
} from "@/lib/upload-selection";
import { outcomeUnknown, withoutStored } from "@/lib/upload-retry";

export type UploadState =
  | { phase: "idle" }
  | { phase: "uploading"; percent: number; files: number }
  | {
      phase: "done";
      stored: number;
      /** Not sent again: the project held them already. */
      leftOut: number;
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
  /**
   * Called with the ids of what was stored, and after a Retry also of the files it left out because
   * the project holds them already.
   */
  onStored?: (ids: string[]) => void,
) {
  const client = useQueryClient();
  const [state, setState] = useState<UploadState>({ phase: "idle" });
  const abort = useRef<AbortController | null>(null);
  const last = useRef<UploadSelection | null>(null);

  // The last try ended without saying what the server stored.
  const unsure = useRef(false);

  const mutation = useMutation({
    meta: { silent: true },
    mutationFn: async ({
      selection,
      signal,
      check,
    }: {
      selection: UploadSelection;
      signal: AbortSignal;
      /** Leave out what the project holds already. */
      check: boolean;
    }) => {
      let sending: UploadSelection = selection;
      let leftOut = 0;
      let heldIds: string[] = [];
      if (check && projectId) {
        const { data } = await api.GET("/api/v1/projects/{project_id}", {
          params: { path: { project_id: projectId } },
          signal,
        });
        const rest = await withoutStored(selection, data!.files);
        ({ leftOut, heldIds } = rest);
        if (!rest.selection) {
          return { stored: [], leftOut, heldIds, answer: null };
        }
        sending = rest.selection;
        const files = filesOf(sending).length;
        setState((now) =>
          now.phase === "uploading" ? { ...now, files } : now,
        );
      }
      const { path, field, params } = endpointFor(sending, projectId);
      const answer: unknown = await uploadFiles(
        path,
        field as never,
        filesOf(sending),
        {
          params: params as never,
          signal,
          onProgress: (percent) =>
            setState((now) =>
              now.phase === "uploading" ? { ...now, percent } : now,
            ),
        },
      );
      const stored: { id?: string }[] =
        sending.kind === "file"
          ? [answer as { id?: string }]
          : ((answer as IngestResult).documents ?? []);
      return { stored, leftOut, heldIds, answer };
    },
    onSuccess: ({ stored, leftOut, heldIds, answer }) => {
      unsure.current = false;
      setState({
        phase: "done",
        stored: stored.length,
        leftOut,
        ...issuesOf(answer),
      });
      onStored?.([
        ...heldIds,
        ...stored.flatMap((document) => document.id ?? []),
      ]);
    },
    onError: (error) => {
      if (isAbortError(error)) {
        unsure.current = true;
        setState({ phase: "cancelled" });
      } else {
        const failure = toApiError(error);
        // A refusal says nothing about what an earlier, unanswered try stored.
        unsure.current ||= outcomeUnknown(failure);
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

  const send = (selection: UploadSelection, check: boolean) => {
    if (abort.current) return; // one at a time
    if (!check) unsure.current = false;
    abort.current = new AbortController();
    last.current = selection;
    setState({
      phase: "uploading",
      percent: 0,
      files: filesOf(selection).length,
    });
    mutation.mutate({ selection, signal: abort.current.signal, check });
  };

  return {
    state,
    start: (selection: UploadSelection) => send(selection, false),
    cancel: () => abort.current?.abort(),
    /**
     * Sends the same selection again. After a try whose outcome is not known, only the files that
     * the project does not hold by name and size.
     */
    retry: () => {
      if (last.current) send(last.current, unsure.current);
    },
    reset: () => {
      if (!abort.current) setState({ phase: "idle" });
    },
  };
}
