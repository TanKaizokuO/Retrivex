"use client";

import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import type { UploadState } from "@/components/upload/use-upload";
import type { IngestIssue } from "@/lib/api/types";
import { retryHelps, waitNote } from "@/lib/refusal";
import { outcomeUnknown } from "@/lib/upload-retry";

const SHOWN = 50;

function Issues({ title, issues }: { title: string; issues: IngestIssue[] }) {
  if (issues.length === 0) return null;
  return (
    <div>
      <p className="font-medium">{title}</p>
      <ul className="list-disc pl-5 wrap-anywhere">
        {issues.slice(0, SHOWN).map((issue, index) => (
          <li key={index}>
            {issue.filename ? `${issue.filename}: ` : ""}
            {issue.message}
          </li>
        ))}
      </ul>
      {issues.length > SHOWN ? <p>And {issues.length - SHOWN} more.</p> : null}
    </div>
  );
}

const count = (n: number) => `${n} ${n === 1 ? "file" : "files"}`;

/** Progress, the cancel button and the per-file outcome of a `useUpload`. */
export function UploadStatus({
  state,
  onCancel,
  onRetry,
  onDismiss,
}: {
  state: UploadState;
  onCancel: () => void;
  onRetry: () => void;
  onDismiss: () => void;
}) {
  if (state.phase === "idle") return null;
  if (state.phase === "uploading") {
    return (
      <div className="flex flex-wrap items-end gap-3">
        <Progress
          className="min-w-40 flex-1"
          value={state.percent}
          label={
            state.percent >= 100
              ? "Waiting for the server"
              : `Uploading ${count(state.files)}`
          }
        />
        <Button size="sm" onClick={onCancel}>
          Cancel upload
        </Button>
      </div>
    );
  }
  const failed = state.phase === "error";
  return (
    <div
      role={failed ? "alert" : "status"}
      className={
        failed
          ? "flex flex-col items-start gap-2 rounded-md border border-danger bg-danger-soft p-3"
          : "flex flex-col items-start gap-2 rounded-md border border-border bg-surface p-3"
      }
    >
      {state.phase === "cancelled" ? (
        <p>
          Upload cancelled. Files the server had already received may be saved.
          Retry sends only those the project does not have.
        </p>
      ) : state.phase === "done" ? (
        <>
          <p className="font-medium">{count(state.stored)} uploaded</p>
          {state.leftOut > 0 ? (
            <p>
              {count(state.leftOut)} left out: the project already has{" "}
              {state.leftOut === 1 ? "it" : "them"}, with the same name and
              size.
            </p>
          ) : null}
          <Issues title="Not uploaded" issues={state.failed} />
          <Issues title="Skipped" issues={state.skipped} />
        </>
      ) : (
        <>
          <p className="font-medium wrap-anywhere text-danger">
            {state.error.message}
          </p>
          {waitNote(state.error) ? <p>{waitNote(state.error)}</p> : null}
          {outcomeUnknown(state.error) ? (
            <p>
              The files may already be stored: see the file list. Retry sends
              only those the project does not have.
            </p>
          ) : null}
          {state.error.requestId ? (
            <p className="font-mono text-xs break-all">
              Request ID: {state.error.requestId}
            </p>
          ) : null}
          <Issues title="Not uploaded" issues={state.failed} />
          <Issues title="Skipped" issues={state.skipped} />
        </>
      )}
      <div className="flex gap-2">
        {state.phase === "cancelled" ||
        (state.phase === "error" && retryHelps(state.error)) ? (
          <Button size="sm" onClick={onRetry}>
            Retry
          </Button>
        ) : null}
        <Button size="sm" variant="ghost" onClick={onDismiss}>
          Dismiss
        </Button>
      </div>
    </div>
  );
}
