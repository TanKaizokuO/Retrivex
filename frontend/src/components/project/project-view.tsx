"use client";

import { useRouter } from "next/navigation";
import {
  Activity,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";

import { PageHeader } from "@/components/page-header";
import { AiSelectionView } from "@/components/project/ai-selection";
import { AnalysisPanel } from "@/components/project/analysis-panel";
import { ChunkRunPanel } from "@/components/project/chunk-run-panel";
import { CorpusConfig } from "@/components/project/corpus-config";
import {
  DOCUMENTS_POLL_MS,
  FileList,
  useDocuments,
} from "@/components/project/file-list";
import { ProjectHeader } from "@/components/project/header";
import { ProfileCard } from "@/components/project/profile-card";
import { QueryPanel } from "@/components/project/query-panel";
import { RecommendationView } from "@/components/project/recommendation-view";
import { UploadPanel } from "@/components/project/upload-panel";
import {
  useProjectActions,
  useRefreshAroundProject,
} from "@/components/projects/use-project-actions";
import { ErrorState, NotFoundState } from "@/components/states";
import { Skeleton } from "@/components/ui/skeleton";
import { $api, toApiError } from "@/lib/api/client";
import type { ProjectDetail } from "@/lib/api/types";
import { useOwnParam } from "@/lib/use-own-param";

export function ProjectSkeleton() {
  return (
    <div role="status" className="flex flex-col gap-6 pt-8">
      <span className="sr-only">Loading the project</span>
      <Skeleton className="h-7 w-1/3" />
      <Skeleton className="h-4 w-2/3" />
      <Skeleton className="h-32 w-full" />
      <Skeleton className="h-48 w-full" />
    </div>
  );
}

function NotFound() {
  return (
    <div className="pt-8">
      <NotFoundState
        what="Project"
        href="/projects"
        linkLabel="Go to projects"
      />
    </div>
  );
}

export function Project({ id }: { id: string }) {
  const router = useRouter();
  const actions = useProjectActions();
  const refresh = useRefreshAroundProject();
  // The project as it was when its deletion began: nothing of it is asked for after that.
  const [doomed, setDoomed] = useState<ProjectDetail | null>(null);
  const [page, setPage] = useState(1);

  const shown = useRef(false);
  useLayoutEffect(() => {
    shown.current = true;
    return () => {
      shown.current = false;
      // A page that was left is kept; coming back to it must ask the server again.
      setDoomed(null);
    };
  }, []);

  const query = $api.useQuery(
    "get",
    "/api/v1/projects/{project_id}",
    { params: { path: { project_id: id } } },
    {
      enabled: !doomed,
      // Asked for again while any file of the project is being processed.
      refetchInterval: (answer) =>
        answer.state.data?.unprocessed_files ? DOCUMENTS_POLL_MS : false,
    },
  );
  const documents = useDocuments(id, page, !doomed);

  // Chunks, files and type of the project change when processing ends: ask once, then. Counted
  // over the whole project: the page on screen may hold none of the files still running.
  const unprocessed = query.data?.unprocessed_files;
  const wasProcessing = useRef(false);
  useEffect(() => {
    if (unprocessed === undefined) return;
    if (wasProcessing.current && unprocessed === 0) void refresh();
    wasProcessing.current = unprocessed > 0;
  }, [unprocessed, refresh]);

  const project = doomed ?? query.data;
  const missing = query.isError && toApiError(query.error).status === 404;
  if (!doomed && missing) return <NotFound />;
  if (!project) {
    if (!query.isError) return <ProjectSkeleton />;
    return (
      <>
        <PageHeader title="Project" />
        <ErrorState error={query.error} onRetry={() => void query.refetch()} />
      </>
    );
  }

  const archived = project.status === "archived";
  const remove = async () => {
    setDoomed(project);
    try {
      await actions.remove(project);
    } catch (error) {
      setDoomed(null);
      throw error;
    }
    if (shown.current) router.replace("/projects");
  };

  return (
    <>
      <ProjectHeader project={project} onDelete={remove} />
      {doomed ? <p role="status">Deleting the project</p> : null}
      {/* Hidden while the project is being deleted: a hidden panel keeps what was typed, but
          asks for nothing and follows no job. */}
      <Activity mode={doomed ? "hidden" : "visible"}>
        <div className="flex min-w-0 flex-col gap-6">
          {query.isError ? (
            <ErrorState
              error={query.error}
              onRetry={() => void query.refetch()}
            />
          ) : null}
          {archived ? (
            <p className="rounded-md bg-warn-soft p-3 text-warn">
              This project is archived. Unarchive to make changes.
            </p>
          ) : null}
          <UploadPanel
            projectId={id}
            archived={archived}
            onStart={() => setPage(1)}
          />
          <FileList
            projectId={id}
            archived={archived}
            documents={documents}
            page={page}
            onPage={setPage}
          />
          <ChunkRunPanel project={project} />
          <AnalysisPanel project={project} />
          {project.content_profile ? (
            <ProfileCard profile={project.content_profile} />
          ) : null}
          <RecommendationView project={project} archived={archived} />
          {project.analysis_result?.ai_selection ? (
            <AiSelectionView
              selection={project.analysis_result.ai_selection}
              current={project.analysis_result.corpus_fingerprint}
            />
          ) : null}
          <QueryPanel project={project} />
          <CorpusConfig config={project.corpus_config} />
        </div>
      </Activity>
    </>
  );
}

export function ProjectView() {
  const id = useOwnParam("id");
  // Another project starts with nothing of the last one.
  return <Project key={id} id={id} />;
}
