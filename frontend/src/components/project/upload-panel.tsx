"use client";

import { Card } from "@/components/ui/card";
import { UploadStatus } from "@/components/upload/upload-status";
import { UploadZone } from "@/components/upload/upload-zone";
import { useUpload } from "@/components/upload/use-upload";

/** Files into this project: the zone, the progress and what happened to each file. */
export function UploadPanel({
  projectId,
  archived,
  onStart,
}: {
  projectId: string;
  archived: boolean;
  /** An upload is about to be sent. */
  onStart: () => void;
}) {
  const upload = useUpload(projectId);
  return (
    <Card title="Upload files">
      <div className="flex min-w-0 flex-col gap-3">
        {archived ? (
          <p className="text-muted">Unarchive to make changes.</p>
        ) : null}
        <UploadZone
          compact
          submitLabel="Upload files"
          // A second selection while one is being sent would be dropped.
          disabled={archived || upload.state.phase === "uploading"}
          onSubmit={(selection) => {
            onStart();
            upload.start(selection);
          }}
        />
        <UploadStatus
          state={upload.state}
          onCancel={upload.cancel}
          onRetry={() => {
            if (!archived) upload.retry();
          }}
          onDismiss={upload.reset}
        />
      </div>
    </Card>
  );
}
