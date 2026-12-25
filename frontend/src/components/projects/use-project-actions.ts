"use client";

import { useQueryClient, type Query } from "@tanstack/react-query";

import { toast } from "@/components/ui/toast";
import { $api } from "@/lib/api/client";
import type { Project } from "@/lib/api/types";

const ONE = "/api/v1/projects/{project_id}";

/** A query of the lists, the totals or one project (keys are `[method, path, init]`). */
function isProjectQuery(query: Query): boolean {
  const path = query.queryKey[1];
  return typeof path === "string" && path.startsWith("/api/v1/projects");
}

/** Call after anything that changes a project, so no list or total stays stale. */
export function useRefreshProjects(): () => Promise<void> {
  const client = useQueryClient();
  return () => client.invalidateQueries({ predicate: isProjectQuery });
}

/** For when one project was just read and found changed: everything around it, not it again. */
export function useRefreshAroundProject(): () => Promise<void> {
  const client = useQueryClient();
  return () =>
    client.invalidateQueries({
      predicate: (query) => isProjectQuery(query) && query.queryKey[1] !== ONE,
    });
}

/**
 * Archive, unarchive and delete. `archive` and `unarchive` report failures as a toast. `remove`
 * rejects instead, for a `ConfirmDialog` to show; it resolves once the lists are fresh.
 */
export function useProjectActions() {
  const client = useQueryClient();
  const refresh = useRefreshProjects();
  // Also after a failure: the project may be gone already (404).
  const update = $api.useMutation("patch", ONE, { onSettled: refresh });
  const destroy = $api.useMutation("delete", ONE, {
    meta: { silent: true },
    onSuccess: (_answer, { params }) => {
      // Asking for a deleted project again would only be a 404.
      client.removeQueries({
        predicate: (query) =>
          isProjectQuery(query) &&
          (query.queryKey[2] as { params?: { path?: { project_id?: string } } })
            ?.params?.path?.project_id === params.path.project_id,
      });
      toast.success("Project deleted");
    },
    onSettled: refresh,
  });

  const setStatus = (
    project: Project,
    status: "active" | "archived",
    done?: () => void,
  ) =>
    update.mutate(
      { params: { path: { project_id: project.id } }, body: { status } },
      {
        onSuccess: () => {
          toast.success(
            status === "archived" ? "Project archived" : "Project unarchived",
          );
          done?.();
        },
      },
    );

  return {
    /** `done` runs once it has happened and the lists are fresh. */
    archive: (project: Project, done?: () => void) =>
      setStatus(project, "archived", done),
    unarchive: (project: Project, done?: () => void) =>
      setStatus(project, "active", done),
    remove: async (project: Project): Promise<void> => {
      await destroy.mutateAsync({
        params: { path: { project_id: project.id } },
      });
    },
  };
}
