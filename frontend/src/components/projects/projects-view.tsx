"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useRef, useState } from "react";

import { CreateProjectDialog } from "@/components/projects/create-project-dialog";
import {
  ProjectCard,
  type ProjectAction,
} from "@/components/projects/project-card";
import { useProjectActions } from "@/components/projects/use-project-actions";
import { PageHeader } from "@/components/page-header";
import { EmptyState, ErrorState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs } from "@/components/ui/tabs";
import { useFocusAfterRemoval } from "@/components/use-focus-after-removal";
import { $api } from "@/lib/api/client";
import type { Project } from "@/lib/api/types";

const PER_PAGE = 24;
const GRID = "grid gap-3 sm:grid-cols-2 lg:grid-cols-3";

type Status = "active" | "archived";

function useProjectList(status: Status) {
  return $api.useInfiniteQuery(
    "get",
    "/api/v1/projects",
    { params: { query: { status, per_page: PER_PAGE } } },
    {
      pageParamName: "page",
      initialPageParam: 1,
      getNextPageParam: (last) =>
        last.page * last.per_page < last.total ? last.page + 1 : undefined,
    },
  );
}

export function ProjectsSkeleton() {
  return (
    <div role="status" className={GRID}>
      <span className="sr-only">Loading projects</span>
      {[0, 1, 2].map((n) => (
        <Skeleton key={n} className="h-32" />
      ))}
    </div>
  );
}

function ProjectList({
  status,
  list,
  onAction,
  onCreate,
}: {
  status: Status;
  list: ReturnType<typeof useProjectList>;
  onAction: (action: ProjectAction, project: Project) => void;
  onCreate: () => void;
}) {
  const failure = list.isError ? (
    <ErrorState
      error={list.error}
      onRetry={() =>
        void (list.isFetchNextPageError ? list.fetchNextPage() : list.refetch())
      }
    />
  ) : null;
  if (!list.data) return failure ?? <ProjectsSkeleton />;

  // Pages are cut by position, so a project updated in between can be on two of them.
  const projects = [
    ...new Map(
      list.data.pages.flatMap((page) => page.items).map((p) => [p.id, p]),
    ).values(),
  ];
  return (
    <div className="flex flex-col gap-3">
      {failure}
      {projects.length === 0 ? (
        status === "active" ? (
          <EmptyState
            title="No active projects"
            body="A project holds your files, their chunks and the settings for both."
            action={
              <Button variant="primary" onClick={onCreate}>
                Create a project
              </Button>
            }
          />
        ) : (
          <EmptyState title="No archived projects" />
        )
      ) : (
        <ul className={GRID}>
          {projects.map((project) => (
            <ProjectCard
              key={project.id}
              project={project}
              onAction={onAction}
              now={list.dataUpdatedAt}
            />
          ))}
        </ul>
      )}
      {list.hasNextPage ? (
        <Button
          className="self-center"
          loading={list.isFetchingNextPage}
          onClick={() => void list.fetchNextPage()}
        >
          Load more
        </Button>
      ) : null}
    </div>
  );
}

export function ProjectsView() {
  const router = useRouter();
  const search = useSearchParams();
  const status: Status =
    search.get("status") === "archived" ? "archived" : "active";
  // Both are loaded, for the counts on the tabs.
  const lists = {
    active: useProjectList("active"),
    archived: useProjectList("archived"),
  };
  const actions = useProjectActions();
  const [creating, setCreating] = useState(false);
  const [doomed, setDoomed] = useState<Project | null>(null);
  const [confirming, setConfirming] = useState(false);
  const cards = useRef<HTMLDivElement>(null);
  const title = useRef<HTMLHeadingElement>(null);
  const focus = useFocusAfterRemoval(cards, title);

  const act = (action: ProjectAction, project: Project) => {
    focus.remember();
    if (action === "archive") actions.archive(project, () => focus.moveOn());
    else if (action === "unarchive") {
      actions.unarchive(project, () => focus.moveOn());
    } else {
      setDoomed(project);
      setConfirming(true);
    }
  };

  const tab = (value: Status, label: string) => ({
    value,
    label,
    count: lists[value].data?.pages.at(-1)?.total,
  });

  return (
    <>
      <PageHeader
        title="Projects"
        titleRef={title}
        actions={
          <Button variant="primary" onClick={() => setCreating(true)}>
            New project
          </Button>
        }
      />
      <div ref={cards} className="min-w-0">
      <Tabs
        value={status}
        onValueChange={(value) =>
          router.replace(
            value === "archived" ? "/projects?status=archived" : "/projects",
            { scroll: false },
          )
        }
        items={[tab("active", "Active"), tab("archived", "Archived")]}
      >
        <ProjectList
          status={status}
          list={lists[status]}
          onAction={act}
          onCreate={() => setCreating(true)}
        />
      </Tabs>
      </div>
      <CreateProjectDialog open={creating} onOpenChange={setCreating} />
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Delete project"
        body={
          <>
            <span className="font-medium text-fg wrap-anywhere">
              {doomed?.name}
            </span>{" "}
            will be deleted with all its files and chunks. This cannot be
            undone.
          </>
        }
        onCloseAutoFocus={focus.onCloseAutoFocus}
        confirmLabel="Delete project"
        onConfirm={async () => {
          if (!doomed) return;
          await actions.remove(doomed);
          focus.removed();
        }}
      />
    </>
  );
}
