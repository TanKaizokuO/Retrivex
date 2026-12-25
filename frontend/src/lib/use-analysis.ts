"use client";

/**
 * Sends files to be analysed, and the one hand-off a single-file report has. Both drop their
 * request when the page is left (`useLatestRequest`); neither keeps anything in the browser.
 */
import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";

import { toast } from "@/components/ui/toast";
import { ApiError, toApiError } from "@/lib/api/errors";
import type {
  CorpusAnalysis,
  FileAnalysis,
  PipelineChoices,
} from "@/lib/api/types";
import { uploadFiles } from "@/lib/api/upload";
import { visualizerUrl } from "@/lib/chunk-config";
import { isSignedOut } from "@/lib/session";
import { filesOf, isZip, type UploadSelection } from "@/lib/upload-selection";
import { useLatestRequest } from "@/lib/use-latest-request";

export type Priority = CorpusAnalysis["priority"];
export type Budget = CorpusAnalysis["budget"];

export interface AnalysisOptions {
  priority: Priority;
  budget: Budget;
}

/** The server's defaults. */
export const DEFAULT_OPTIONS: AnalysisOptions = {
  priority: "accuracy",
  budget: "moderate",
};

/** What was sent, kept for the later actions so that they use the same files. */
export interface Asked extends AnalysisOptions {
  selection: UploadSelection;
  startedAt: number;
}

export type Answer =
  | { kind: "file"; analysis: FileAnalysis }
  | { kind: "corpus"; result: CorpusAnalysis };

export type AnalysisPhase =
  "idle" | "running" | "done" | "failed" | "cancelled";

/** One file that is not an archive is analysed by itself; anything else is a corpus. */
export function singleFile(selection: UploadSelection): File | null {
  if (selection.kind === "file") return selection.file;
  if (selection.kind !== "batch" || selection.files.length !== 1) return null;
  const { file } = selection.files[0];
  return isZip(file.name) ? null : file;
}

/** A failure as a toast that says what failed, with the server's reason and request ID. */
function failed(title: string, error: unknown): void {
  if (isSignedOut(error)) return; // the login page is next
  const { status, code, message, requestId } = toApiError(error);
  toast.error(
    new ApiError({
      status,
      code,
      requestId,
      message: `${title}: ${message}`,
    }),
  );
}

/** `failTitle` starts the toast of a failure: "Analysis failed". */
export function useAnalyze(failTitle: string) {
  const request = useLatestRequest<Answer>();
  const [asked, setAsked] = useState<Asked | null>(null);
  const [percent, setPercent] = useState(0);
  const runs = useRef(0);

  const send = (
    selection: UploadSelection,
    options: AnalysisOptions = DEFAULT_OPTIONS,
  ) => {
    const { priority, budget } = options;
    setAsked({ selection, priority, budget, startedAt: Date.now() });
    setPercent(0);
    runs.current += 1;
    request.run(String(runs.current), async (signal): Promise<Answer> => {
      const upload = {
        signal,
        onProgress: setPercent,
        params: { query: { priority, budget } },
      };
      try {
        const one = singleFile(selection);
        if (one) {
          const analysis = await uploadFiles(
            "/api/v1/analyze",
            "file",
            [one],
            upload,
          );
          return { kind: "file", analysis };
        }
        const result = await uploadFiles(
          "/api/v1/analyze/corpus",
          "files",
          filesOf(selection),
          upload,
        );
        if (result.status === "failed" && !signal.aborted) {
          toast.error(
            `${failTitle}: ${result.error ?? "No file could be analysed"}`,
          );
        }
        return { kind: "corpus", result };
      } catch (error) {
        if (!signal.aborted) failed(failTitle, error);
        throw error;
      }
    });
  };

  const phase: AnalysisPhase =
    request.status === "pending"
      ? "running"
      : request.status === "done"
        ? "done"
        : request.status === "error"
          ? "failed"
          : asked
            ? "cancelled"
            : "idle";

  return {
    phase,
    asked,
    percent,
    /** Which run the answer belongs to. */
    run: request.id,
    answer: request.status === "done" ? request.data : null,
    error: request.status === "error" ? toApiError(request.error) : null,
    analyze: send,
    /** Aborts a running request; what was picked is kept, to send again. */
    cancel: request.reset,
    again: () => {
      if (asked) send(asked.selection, asked);
    },
    /** Forgets the answer and the files. */
    dismiss: () => {
      request.reset();
      setAsked(null);
    },
  };
}

/**
 * The analysis stored nothing, so the file is uploaded now, and the visualizer is opened on the
 * new document with the recommended settings. One upload per press.
 */
export function useContinueToVisualizer() {
  const router = useRouter();
  const client = useQueryClient();
  const request = useLatestRequest<void>();
  const runs = useRef(0);

  return {
    continuing: request.status === "pending",
    /** Why the upload was refused, to be said where it was asked for. */
    error: request.status === "error" ? toApiError(request.error) : null,
    reset: request.reset,
    proceed(file: File, chunking: PipelineChoices["chunking"]) {
      if (request.status === "pending") return;
      runs.current += 1;
      let documentId = "";
      request.run(
        String(runs.current),
        async (signal) => {
          try {
            const document = await uploadFiles(
              "/api/v1/documents",
              "file",
              [file],
              { signal },
            );
            documentId = document.id;
          } catch (error) {
            if (!signal.aborted) failed("Upload failed", error);
            throw error;
          } finally {
            // Also after a failure or a dismissal: the server may have stored the file.
            void client.invalidateQueries({
              predicate: (query) =>
                String(query.queryKey[1]).startsWith("/api/v1/documents"),
            });
          }
        },
        {
          onSuccess: () =>
            router.push(
              visualizerUrl({
                documentId,
                method: chunking.method,
                size: chunking.chunk_size,
                overlap: chunking.overlap,
                autorun: true,
              }),
            ),
        },
      );
    },
  };
}
