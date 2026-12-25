"use client";

import { keepPreviousData } from "@tanstack/react-query";
import { Ellipsis } from "lucide-react";
import Link from "next/link";
import { Fragment, useEffect, useRef, useState } from "react";

import { useRefreshProjects } from "@/components/projects/use-project-actions";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Menu } from "@/components/ui/menu";
import { Table, Td, Th } from "@/components/ui/table";
import { $api } from "@/lib/api/client";
import { ITEM_ACTIONS, useFocusAfterRemoval } from "@/components/use-focus-after-removal";
import type { Document } from "@/lib/api/types";
import { formatBytes, formatCount } from "@/lib/format";

export const FILES_PER_PAGE = 100;
export const DOCUMENTS_POLL_MS = 2000;

/** Whether a file of this page is still being processed. */
export function isProcessing(items: readonly Document[] | undefined): boolean {
  return Boolean(
    items?.some(
      (item) => item.status === "pending" || item.status === "processing",
    ),
  );
}

/**
 * One page of the project's files. Asked for again every few seconds only while a file is being
 * processed, and not while the tab or the page is hidden.
 */
export function useDocuments(projectId: string, page: number, enabled: boolean) {
  return $api.useQuery(
    "get",
    "/api/v1/projects/{project_id}/documents",
    {
      params: {
        path: { project_id: projectId },
        query: { page, per_page: FILES_PER_PAGE },
      },
    },
    {
      enabled,
      placeholderData: keepPreviousData,
      refetchInterval: (query) =>
        isProcessing(query.state.data?.items) ? DOCUMENTS_POLL_MS : false,
    },
  );
}

const OPTIONAL = "hidden sm:table-cell";

export function FileList({
  projectId,
  archived,
  documents,
  page,
  onPage,
}: {
  projectId: string;
  archived: boolean;
  documents: ReturnType<typeof useDocuments>;
  page: number;
  onPage: (page: number) => void;
}) {
  const refresh = useRefreshProjects();
  const reprocess = $api.useMutation(
    "post",
    "/api/v1/documents/{document_id}/reprocess",
    { onSettled: refresh },
  );
  // The same, for a dialog that shows the error itself.
  const confirmed = $api.useMutation(
    "post",
    "/api/v1/documents/{document_id}/reprocess",
    { meta: { silent: true }, onSettled: refresh },
  );
  const remove = $api.useMutation(
    "delete",
    "/api/v1/projects/{project_id}/files/{file_id}",
    { meta: { silent: true }, onSettled: refresh },
  );
  const [asking, setAsking] = useState<{
    file: Document;
    action: "reprocess" | "remove";
  } | null>(null);
  const [open, setOpen] = useState(false);
  const section = useRef<HTMLElement>(null);
  const title = useRef<HTMLHeadingElement>(null);
  const focus = useFocusAfterRemoval(section, title);

  const ask = (file: Document, action: "reprocess" | "remove") => {
    focus.remember();
    setAsking({ file, action });
    setOpen(true);
  };
  const again = (file: Document) => {
    // Reprocessing drops the file's chunks, so that is asked about first.
    if (file.chunk_count > 0) ask(file, "reprocess");
    else reprocess.mutate({ params: { path: { document_id: file.id } } });
  };

  const data = documents.data;
  const pages = data
    ? Math.max(1, Math.ceil(data.total / FILES_PER_PAGE))
    : 1;
  // The last file of the last page was removed.
  const beyond = Boolean(data) && !documents.isPlaceholderData && page > pages;
  useEffect(() => {
    if (beyond) onPage(pages);
  }, [beyond, pages, onPage]);

  return (
    <section ref={section} aria-labelledby="files-title" className="min-w-0">
      <h2
        ref={title}
        tabIndex={-1}
        id="files-title"
        className="mb-3 text-base font-semibold"
      >
        Files
      </h2>
      <div className="flex min-w-0 flex-col gap-3">
        {archived ? (
          <p className="text-13 text-muted">
            Unarchive to make changes to files.
          </p>
        ) : null}
        {documents.isError ? (
          <ErrorState
            error={documents.error}
            onRetry={() => void documents.refetch()}
          />
        ) : null}
        {!data ? (
          documents.isError ? null : (
            <LoadingState label="Loading files" />
          )
        ) : data.total === 0 ? (
          <EmptyState title="No files yet" body="Upload files to chunk them." />
        ) : (
          <Table aria-label="Files">
            <thead>
              <tr>
                <Th>Name</Th>
                <Th className={OPTIONAL}>Type</Th>
                <Th numeric className={OPTIONAL}>
                  Size
                </Th>
                <Th numeric>Chunks</Th>
                <Th>Status</Th>
                <Th>
                  <span className="sr-only">Actions</span>
                </Th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((file) => (
                <Fragment key={file.id}>
                  <tr>
                    <Td className="min-w-32 wrap-anywhere">
                      <Link
                        className="link"
                        href={`/visualizer?documentId=${file.id}`}
                        prefetch={false}
                      >
                        {file.original_filename}
                      </Link>
                    </Td>
                    <Td className={OPTIONAL}>{file.file_type}</Td>
                    <Td numeric className={OPTIONAL}>
                      {formatBytes(file.file_size_bytes)}
                    </Td>
                    <Td numeric>{formatCount(file.chunk_count)}</Td>
                    <Td>
                      <StatusBadge status={file.status} />
                    </Td>
                    <Td className="w-10">
                      <Menu
                        trigger={
                          <Button
                            variant="ghost"
                            size="sm"
                            aria-label={`Actions for ${file.original_filename}`}
                            {...{ [ITEM_ACTIONS]: true }}
                          >
                            <Ellipsis size={16} aria-hidden />
                          </Button>
                        }
                        items={[
                          {
                            label: "Reprocess",
                            disabled: archived || isProcessing([file]),
                            onSelect: () => again(file),
                          },
                          {
                            label: "Remove",
                            danger: true,
                            disabled: archived,
                            onSelect: () => ask(file, "remove"),
                          },
                        ]}
                      />
                    </Td>
                  </tr>
                  {file.status === "failed" ? (
                    <tr className="border-t-0!">
                      <Td colSpan={6} className="pt-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <p className="min-w-0 text-xs wrap-anywhere text-danger">
                            {file.error ?? "Processing failed."}
                          </p>
                          <Button
                            size="sm"
                            disabled={archived}
                            onClick={(event) => {
                              // This button goes once the file is pending again: the focus
                              // moves to the button of its row, which stays.
                              if (file.chunk_count === 0) {
                                event.currentTarget
                                  .closest("tr")
                                  ?.previousElementSibling?.querySelector<HTMLElement>(
                                    `[${ITEM_ACTIONS}]`,
                                  )
                                  ?.focus();
                              }
                              again(file);
                            }}
                          >
                            Reprocess
                          </Button>
                        </div>
                      </Td>
                    </tr>
                  ) : null}
                </Fragment>
              ))}
            </tbody>
          </Table>
        )}
        {pages > 1 ? (
          <div className="flex items-center gap-2 text-13">
            <Button
              size="sm"
              disabled={page <= 1}
              onClick={() => onPage(page - 1)}
            >
              Previous page
            </Button>
            <span>
              Page {page} of {pages}
            </span>
            <Button
              size="sm"
              disabled={page >= pages}
              onClick={() => onPage(page + 1)}
            >
              Next page
            </Button>
          </div>
        ) : null}
      </div>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title={
          asking?.action === "remove" ? "Remove file" : "Reprocess this file"
        }
        body={
          <>
            <span className="font-medium wrap-anywhere text-fg">
              {asking?.file.original_filename}
            </span>{" "}
            {asking?.action === "remove"
              ? "and its chunks will be deleted. This cannot be undone."
              : "will be read again. Its chunks are deleted until you run chunking again."}
          </>
        }
        onCloseAutoFocus={focus.onCloseAutoFocus}
        confirmLabel={
          asking?.action === "remove" ? "Remove file" : "Reprocess file"
        }
        onConfirm={async () => {
          if (!asking) return;
          if (asking.action === "remove") {
            await remove.mutateAsync({
              params: {
                path: { project_id: projectId, file_id: asking.file.id },
              },
            });
            focus.removed();
          } else {
            await confirmed.mutateAsync({
              params: { path: { document_id: asking.file.id } },
            });
          }
        }}
      />
    </section>
  );
}
