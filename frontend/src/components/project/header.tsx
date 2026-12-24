"use client";

import { useState } from "react";

import { PageHeader } from "@/components/page-header";
import { useProjectActions } from "@/components/projects/use-project-actions";
import { StatusBadge } from "@/components/status-badge";
import { Button, LinkButton } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import type { ProjectDetail } from "@/lib/api/types";
import { formatCount } from "@/lib/format";

/** The name, what the project holds, and the actions on the project itself. */
export function ProjectHeader({
  project,
  onDelete,
}: {
  project: ProjectDetail;
  /** Rejects when the project was not deleted; the dialog shows why. */
  onDelete: () => Promise<void>;
}) {
  const actions = useProjectActions();
  const [confirming, setConfirming] = useState(false);
  const archived = project.status === "archived";

  return (
    <>
      <PageHeader
        title={<span className="wrap-anywhere">{project.name}</span>}
        description={
          project.description ? (
            <span className="wrap-anywhere whitespace-pre-wrap">
              {project.description}
            </span>
          ) : undefined
        }
        actions={
          <>
            <LinkButton href="/projects">All projects</LinkButton>
            <Button
              onClick={() =>
                archived
                  ? actions.unarchive(project)
                  : actions.archive(project)
              }
            >
              {archived ? "Unarchive" : "Archive"}
            </Button>
            <Button variant="danger" onClick={() => setConfirming(true)}>
              Delete project
            </Button>
          </>
        }
      />
      <dl className="mb-6 flex flex-wrap items-center gap-x-6 gap-y-1 text-13">
        <div className="flex items-center gap-2">
          <dt className="text-muted">Status</dt>
          <dd>
            <StatusBadge status={project.status} />
          </dd>
        </div>
        {[
          ["Files", formatCount(project.total_files)],
          ["Chunks", formatCount(project.total_chunks)],
          ["Type", project.dominant_doc_type ?? "Not available"],
        ].map(([term, value]) => (
          <div key={term} className="flex min-w-0 gap-2">
            <dt className="text-muted">{term}</dt>
            <dd className="font-mono wrap-anywhere tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Delete project"
        body={
          <>
            <span className="font-medium wrap-anywhere text-fg">
              {project.name}
            </span>{" "}
            will be deleted with all its files and chunks. This cannot be
            undone.
          </>
        }
        confirmLabel="Delete project"
        onConfirm={onDelete}
      />
    </>
  );
}
