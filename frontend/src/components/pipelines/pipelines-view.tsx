"use client";

import { keepPreviousData, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { PageHeader } from "@/components/page-header";
import { isPipelineQuery } from "@/components/pipelines/queries";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Table, Td, Th } from "@/components/ui/table";
import { toast } from "@/components/ui/toast";
import { $api } from "@/lib/api/client";
import type { PipelineSummary } from "@/lib/api/types";
import { formatRecent } from "@/lib/format";
import { useCreatePipeline } from "@/lib/use-create-pipeline";

const LIST = "/api/v1/pipelines";
const ONE = "/api/v1/pipelines/{pipeline_id}";
const PER_PAGE = 20;

export function PipelinesView() {
  const client = useQueryClient();
  const [page, setPage] = useState(1);
  const [doomed, setDoomed] = useState<PipelineSummary | null>(null);
  const [confirming, setConfirming] = useState(false);
  const { create, isPending } = useCreatePipeline();
  const pipelines = $api.useQuery(
    "get",
    LIST,
    { params: { query: { page, per_page: PER_PAGE } } },
    { placeholderData: keepPreviousData },
  );
  const projects = $api.useQuery("get", "/api/v1/projects", {
    params: { query: { per_page: 100 } },
  });
  const destroy = $api.useMutation("delete", ONE, {
    meta: { silent: true },
    onSuccess: (_answer, { params }) => {
      // Asking for a deleted pipeline again would only be a 404.
      client.removeQueries({
        queryKey: ["get", ONE, { params: { path: params.path } }],
      });
      toast.success("Pipeline deleted");
    },
    onSettled: () =>
      client.invalidateQueries({ predicate: isPipelineQuery }),
  });
  const names = new Map(
    (projects.data?.items ?? []).map((p) => [p.id, p.name]),
  );
  const data = pipelines.data;
  const pages = data ? Math.max(1, Math.ceil(data.total / data.per_page)) : 1;
  // The last row of the last page was deleted.
  if (data && !pipelines.isPlaceholderData && page > pages) setPage(pages);

  const newPipeline = () =>
    create({
      name: "Untitled Pipeline",
      graph: { nodes: [], edges: [], settings: {} },
    });

  const projectName = (id: string | null | undefined) => {
    if (!id) return "No project";
    if (projects.isPending) return "…";
    return names.get(id) ?? "Another project";
  };

  return (
    <>
      <PageHeader
        title="Pipelines"
        description="Retrieval pipelines as graphs, built and changed on a canvas."
        actions={
          <Button variant="primary" loading={isPending} onClick={newPipeline}>
            New pipeline
          </Button>
        }
      />
      {pipelines.isError && data && (
        <ErrorState
          error={pipelines.error}
          onRetry={() => pipelines.refetch()}
        />
      )}
      {!data ? (
        pipelines.isError ? (
          <ErrorState
            error={pipelines.error}
            onRetry={() => pipelines.refetch()}
          />
        ) : (
          <LoadingState label="Loading pipelines" />
        )
      ) : data.total === 0 ? (
        <EmptyState
          title="No pipelines yet"
          body="Start an empty one here, or build one from a project's recommendation."
        />
      ) : (
        <div className="flex min-w-0 flex-col gap-3">
          <Table aria-label="Pipelines">
            <thead>
              <tr>
                <Th>Name</Th>
                <Th>Project</Th>
                <Th>Status</Th>
                <Th numeric>Nodes</Th>
                <Th>Updated</Th>
                {/* Holds the hidden text inside the table's own scrolling box. */}
                <Th className="relative">
                  <span className="sr-only">Actions</span>
                </Th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((pipeline) => (
                <tr key={pipeline.id}>
                  <Td className="max-w-80 min-w-40">
                    <Link
                      className="link wrap-anywhere"
                      href={`/pipelines/${pipeline.id}`}
                      dir="auto"
                    >
                      {pipeline.name}
                    </Link>
                  </Td>
                  <Td className="max-w-64 min-w-32 wrap-anywhere">
                    <span dir="auto">{projectName(pipeline.project_id)}</span>
                  </Td>
                  <Td>
                    <StatusBadge status={pipeline.status} />
                  </Td>
                  <Td numeric>{pipeline.node_count}</Td>
                  <Td className="whitespace-nowrap">
                    <time dateTime={pipeline.updated_at}>
                      {formatRecent(
                        pipeline.updated_at,
                        pipelines.dataUpdatedAt,
                      )}
                    </time>
                  </Td>
                  <Td>
                    <Button
                      size="sm"
                      variant="ghost"
                      aria-label={`Delete ${pipeline.name}`}
                      onClick={() => {
                        setDoomed(pipeline);
                        setConfirming(true);
                      }}
                    >
                      <Trash2 aria-hidden className="size-4" />
                    </Button>
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
          {pages > 1 && (
            <div className="flex items-center gap-2 text-13">
              <Button
                size="sm"
                disabled={page <= 1}
                onClick={() => setPage(page - 1)}
              >
                Previous page
              </Button>
              <span>
                Page {page} of {pages}
              </span>
              <Button
                size="sm"
                disabled={page >= pages}
                onClick={() => setPage(page + 1)}
              >
                Next page
              </Button>
            </div>
          )}
        </div>
      )}
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Delete pipeline"
        body={
          <>
            <span className="font-medium text-fg wrap-anywhere" dir="auto">
              {doomed?.name}
            </span>{" "}
            will be deleted with its versions and runs. This cannot be undone.
          </>
        }
        confirmLabel="Delete pipeline"
        onConfirm={async () => {
          if (!doomed) return;
          await destroy.mutateAsync({
            params: { path: { pipeline_id: doomed.id } },
          });
        }}
      />
    </>
  );
}
