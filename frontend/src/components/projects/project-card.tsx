"use client";

import { Ellipsis } from "lucide-react";
import Link from "next/link";

import { Button } from "@/components/ui/button";
import { ITEM_ACTIONS } from "@/components/use-focus-after-removal";
import { Menu } from "@/components/ui/menu";
import type { Project } from "@/lib/api/types";
import { formatCount, formatRecent } from "@/lib/format";

export type ProjectAction = "archive" | "unarchive" | "delete";

export interface ProjectCardProps {
  project: Project;
  onAction: (action: ProjectAction, project: Project) => void;
  /** When the list was fetched; "Updated ..." is counted from it. */
  now: number;
}

/** One project in a list. The whole card opens it: the name's link is stretched over the card. */
export function ProjectCard({ project, onAction, now }: ProjectCardProps) {
  const archived = project.status === "archived";
  return (
    <li className="relative flex min-w-0 flex-col gap-2 rounded-md border border-border bg-surface p-4 hover:border-border-strong">
      <div className="flex items-start justify-between gap-2">
        <h2 className="min-w-0 text-base font-semibold wrap-anywhere">
          <Link
            href={`/projects/${project.id}`}
            title={project.name}
            className="line-clamp-3 after:absolute after:inset-0 after:rounded-md"
          >
            {project.name}
          </Link>
        </h2>
        <Menu
          trigger={
            <Button
              variant="ghost"
              size="sm"
              className="relative z-10 shrink-0"
              aria-label={`Actions for ${project.name}`}
              {...{ [ITEM_ACTIONS]: true }}
            >
              <Ellipsis size={16} aria-hidden />
            </Button>
          }
          items={[
            {
              label: archived ? "Unarchive" : "Archive",
              onSelect: () =>
                onAction(archived ? "unarchive" : "archive", project),
            },
            {
              label: "Delete",
              danger: true,
              onSelect: () => onAction("delete", project),
            },
          ]}
        />
      </div>
      {project.description ? (
        <p className="line-clamp-2 text-muted wrap-anywhere">
          {project.description}
        </p>
      ) : null}
      <dl className="mt-auto flex flex-wrap gap-x-4 gap-y-1 text-13">
        {[
          ["Files", formatCount(project.total_files)],
          ["Chunks", formatCount(project.total_chunks)],
          ["Type", project.dominant_doc_type ?? "Not available"],
        ].map(([term, value]) => (
          <div key={term} className="flex min-w-0 gap-1">
            <dt className="text-muted">{term}</dt>
            <dd className="font-mono tabular-nums wrap-anywhere">{value}</dd>
          </div>
        ))}
      </dl>
      <p className="text-xs text-muted">
        Updated{" "}
        <time dateTime={project.updated_at}>
          {formatRecent(project.updated_at, now)}
        </time>
      </p>
    </li>
  );
}
