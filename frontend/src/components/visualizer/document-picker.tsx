"use client";

import { useInfiniteQuery } from "@tanstack/react-query";

import { ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Field, Select } from "@/components/ui/field";
import { api } from "@/lib/api/client";

export interface DocumentPickerProps {
  value: string | null;
  /** The chosen document's name, in case it is not among those listed yet. */
  currentName?: string;
  onPick: (documentId: string) => void;
}

/** The user's documents, newest first. */
export function DocumentPicker({
  value,
  currentName,
  onPick,
}: DocumentPickerProps) {
  const list = useInfiniteQuery({
    queryKey: ["get", "/api/v1/documents", "picker"],
    queryFn: async ({ pageParam, signal }) =>
      (
        await api.GET("/api/v1/documents", {
          params: { query: { page: pageParam, per_page: 100 } },
          signal,
        })
      ).data!,
    initialPageParam: 1,
    getNextPageParam: (last) =>
      last.page * last.per_page < last.total ? last.page + 1 : undefined,
    staleTime: 0,
  });

  if (!list.data) {
    return list.isError ? (
      <ErrorState error={list.error} onRetry={() => void list.refetch()} />
    ) : (
      <LoadingState label="Loading your documents" />
    );
  }
  const documents = list.data.pages.flatMap((page) => page.items);
  const missing = value !== null && !documents.some((d) => d.id === value);
  if (documents.length === 0 && !missing) {
    return (
      <p className="text-13 text-muted">
        You have no documents yet. Upload files into a project first.
      </p>
    );
  }
  return (
    <div className="flex min-w-0 flex-col items-stretch gap-2">
      <Field label="Document">
        <Select
          className="w-full"
          value={value ?? ""}
          onChange={(e) => e.target.value && onPick(e.target.value)}
        >
          <option value="" disabled>
            Choose a document
          </option>
          {missing ? (
            <option value={value}>{currentName ?? "Chosen document"}</option>
          ) : null}
          {documents.map((document) => (
            <option key={document.id} value={document.id}>
              {document.original_filename}
              {document.status === "ready" ? "" : ` (${document.status})`}
            </option>
          ))}
        </Select>
      </Field>
      {list.hasNextPage ? (
        <Button
          size="sm"
          className="self-start"
          loading={list.isFetchingNextPage}
          onClick={() => void list.fetchNextPage()}
        >
          Load more documents
        </Button>
      ) : null}
    </div>
  );
}
