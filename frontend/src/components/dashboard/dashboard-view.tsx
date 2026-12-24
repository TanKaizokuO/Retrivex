"use client";

import Link from "next/link";
import { useState } from "react";

import { CreateProjectDialog } from "@/components/projects/create-project-dialog";
import { EmptyState, ErrorState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, Td, Th } from "@/components/ui/table";
import { $api } from "@/lib/api/client";
import type { ProjectStats } from "@/lib/api/types";
import { formatCount, formatRecent } from "@/lib/format";

const RECENT = 5;
const STATS = "grid grid-cols-2 gap-3 md:grid-cols-4";

const CARDS: [keyof Omit<ProjectStats, "status">, string][] = [
  ["projects", "Projects"],
  ["files", "Files"],
  ["chunks", "Chunks"],
  ["document_types", "Document types"],
];

const LINKS = [
  { href: "/projects", label: "Projects" },
  { href: "/guide", label: "Strategy guide" },
  { href: "/pipelines", label: "Pipelines" },
];

function Totals() {
  const stats = $api.useQuery("get", "/api/v1/projects/stats", {
    params: { query: { status: "active" } },
  });
  return (
    <section aria-label="Totals" className="flex flex-col gap-3">
      {stats.isError ? (
        <ErrorState error={stats.error} onRetry={() => void stats.refetch()} />
      ) : null}
      {stats.data ? (
        <dl className={STATS}>
          {CARDS.map(([key, label]) => (
            <div
              key={key}
              className="min-w-0 rounded-md border border-border bg-surface p-4"
            >
              <dt className="text-xs font-medium text-muted">{label}</dt>
              <dd className="font-mono text-xl font-semibold tabular-nums">
                {formatCount(stats.data[key])}
              </dd>
            </div>
          ))}
        </dl>
      ) : stats.isError ? null : (
        <div role="status" className={STATS}>
          <span className="sr-only">Loading totals</span>
          {CARDS.map(([key]) => (
            <Skeleton key={key} className="h-20" />
          ))}
        </div>
      )}
    </section>
  );
}

function Recent({ onCreate }: { onCreate: () => void }) {
  const list = $api.useQuery("get", "/api/v1/projects", {
    params: { query: { status: "active", per_page: RECENT } },
  });
  return (
    <section aria-labelledby="recent-projects" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="recent-projects" className="text-base font-semibold">
          Recent projects
        </h2>
        <Link href="/projects" className="link">
          View all
        </Link>
      </div>
      {list.isError ? (
        <ErrorState error={list.error} onRetry={() => void list.refetch()} />
      ) : null}
      {!list.data ? (
        list.isError ? null : (
          <div role="status" className="flex flex-col gap-2">
            <span className="sr-only">Loading recent projects</span>
            <Skeleton className="h-8" />
            <Skeleton className="h-8" />
            <Skeleton className="h-8" />
          </div>
        )
      ) : list.data.items.length === 0 ? (
        <EmptyState
          title="No projects yet"
          body="Archived projects are not shown here."
          action={
            <Button variant="primary" onClick={onCreate}>
              Create a project
            </Button>
          }
        />
      ) : (
        <Table aria-labelledby="recent-projects">
          <thead>
            <tr>
              <Th>Name</Th>
              <Th>Type</Th>
              <Th numeric>Files</Th>
              <Th numeric>Chunks</Th>
              <Th>Updated</Th>
            </tr>
          </thead>
          <tbody>
            {list.data.items.map((project) => (
              <tr key={project.id}>
                <Td className="min-w-40">
                  <Link
                    href={`/projects/${project.id}`}
                    className="link line-clamp-2 wrap-anywhere"
                  >
                    {project.name}
                  </Link>
                </Td>
                <Td className="whitespace-nowrap">
                  {project.dominant_doc_type ?? "Not available"}
                </Td>
                <Td numeric>{formatCount(project.total_files)}</Td>
                <Td numeric>{formatCount(project.total_chunks)}</Td>
                <Td className="whitespace-nowrap">
                  <time dateTime={project.updated_at}>
                    {formatRecent(project.updated_at, list.dataUpdatedAt)}
                  </time>
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </section>
  );
}

export function DashboardView() {
  const [creating, setCreating] = useState(false);
  return (
    <div className="flex flex-col gap-6">
      <Totals />
      <Recent onCreate={() => setCreating(true)} />
      <nav aria-label="Quick links" className="flex flex-wrap gap-4">
        {LINKS.map(({ href, label }) => (
          <Link key={href} href={href} className="link">
            {label}
          </Link>
        ))}
      </nav>
      <CreateProjectDialog open={creating} onOpenChange={setCreating} />
    </div>
  );
}
