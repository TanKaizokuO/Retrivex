"use client";

import {
  keepPreviousData,
  useMutation,
  useQueryClient,
} from "@tanstack/react-query";
import { useState } from "react";
import { useStore } from "zustand";

import { useBuilder } from "@/components/builder/context";
import type { NodeConfigProps } from "@/components/builder/slots";
import { isPipelineQuery } from "@/components/pipelines/queries";
import {
  DOCUMENTS_POLL_MS,
  isProcessing,
} from "@/components/project/file-list";
import { ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Checkbox, Field, Input, Select, Textarea } from "@/components/ui/field";
import { toast } from "@/components/ui/toast";
import { UploadStatus } from "@/components/upload/upload-status";
import { UploadZone } from "@/components/upload/upload-zone";
import { useUpload } from "@/components/upload/use-upload";
import { $api, api, toApiError } from "@/lib/api/client";

/** The most documents a source node may name. */
export const MAX_DOCUMENTS = 200;
const PAGE = 50;

/** The project is a property of the pipeline, not of the graph: it is saved as it is chosen. */
function ProjectField() {
  const { store } = useBuilder();
  const client = useQueryClient();
  const pipelineId = useStore(store, (s) => s.pipelineId);
  const projectId = useStore(store, (s) => s.projectId);
  const projects = $api.useQuery("get", "/api/v1/projects", {
    params: { query: { per_page: 100 } },
  });
  const change = useMutation({
    meta: { silent: true },
    mutationFn: async (id: string) => {
      const { data } = await api.PATCH("/api/v1/pipelines/{pipeline_id}", {
        params: { path: { pipeline_id: pipelineId } },
        body: { project_id: id },
      });
      return data!;
    },
    onSuccess: (pipeline) => {
      const before = store.getState().projectId;
      store.getState().syncServer(pipeline);
      client.setQueryData(
        [
          "get",
          "/api/v1/pipelines/{pipeline_id}",
          { params: { path: { pipeline_id: pipelineId } } },
        ],
        pipeline,
      );
      void client.invalidateQueries({ predicate: isPipelineQuery });
      if (before === null) return;
      // Documents chosen from the old project are no documents of the new one.
      let cleared = false;
      for (const node of store.getState().nodes) {
        if (node.type !== "source" || node.data.config?.mode !== "documents") {
          continue;
        }
        store
          .getState()
          .updateConfig(node.id, { mode: "project", document_ids: [] });
        cleared = true;
      }
      if (cleared) {
        toast.success(
          "The chosen documents belonged to the other project and were cleared. Save to keep this.",
        );
      }
    },
    onError: (error) => toast.error(toApiError(error)),
  });
  const items = projects.data?.items ?? [];
  const listed = items.some((project) => project.id === projectId);

  return (
    <div className="flex flex-col gap-1">
      <Field
        label="Project"
        hint={
          projects.data && projects.data.total > items.length
            ? `The first ${items.length} of ${projects.data.total} projects are listed.`
            : "Saved as soon as it is chosen."
        }
      >
        <Select
          className="w-full"
          value={projectId ?? ""}
          disabled={change.isPending || !projects.data}
          onChange={(event) => {
            if (event.target.value) change.mutate(event.target.value);
          }}
        >
          {projectId === null && <option value="">Choose a project</option>}
          {projectId !== null && !listed && (
            <option value={projectId}>This pipeline&apos;s project</option>
          )}
          {items.map((project) => (
            <option key={project.id} value={project.id}>
              {project.name}
            </option>
          ))}
        </Select>
      </Field>
      {projects.isError && !projects.data ? (
        <ErrorState
          error={projects.error}
          onRetry={() => void projects.refetch()}
        />
      ) : null}
    </div>
  );
}

function DocumentList({
  projectId,
  chosen,
  onChange,
}: {
  projectId: string;
  chosen: string[];
  onChange: (ids: string[]) => void;
}) {
  const [page, setPage] = useState(1);
  const documents = $api.useQuery(
    "get",
    "/api/v1/projects/{project_id}/documents",
    {
      params: {
        path: { project_id: projectId },
        query: { page, per_page: PAGE },
      },
    },
    {
      placeholderData: keepPreviousData,
      refetchInterval: (query) =>
        isProcessing(query.state.data?.items) ? DOCUMENTS_POLL_MS : false,
    },
  );
  if (!documents.data) {
    return documents.isError ? (
      <ErrorState
        error={documents.error}
        onRetry={() => void documents.refetch()}
      />
    ) : (
      <LoadingState label="Loading documents" />
    );
  }
  const { items, total } = documents.data;
  const pages = Math.max(1, Math.ceil(total / PAGE));
  return (
    <fieldset className="flex min-w-0 flex-col gap-2">
      <legend className="text-xs font-medium">Documents</legend>
      {total === 0 ? (
        <p className="text-13">This project has no documents yet.</p>
      ) : (
        <ul className="flex max-h-56 flex-col gap-1 overflow-y-auto">
          {items.map((document) => {
            const on = chosen.includes(document.id);
            return (
              <li key={document.id}>
                <label className="flex items-start gap-1 text-13">
                  <Checkbox
                    checked={on}
                    disabled={!on && chosen.length >= MAX_DOCUMENTS}
                    onChange={() =>
                      onChange(
                        on
                          ? chosen.filter((id) => id !== document.id)
                          : [...chosen, document.id],
                      )
                    }
                  />
                  <span dir="auto" className="min-w-0 wrap-anywhere">
                    {document.original_filename}
                    {document.is_processed ? null : (
                      <span className="text-muted"> ({document.status})</span>
                    )}
                  </span>
                </label>
              </li>
            );
          })}
        </ul>
      )}
      {pages > 1 && (
        <div className="flex items-center gap-2 text-13">
          <Button
            size="sm"
            aria-disabled={page <= 1}
            onClick={() => setPage((now) => Math.max(1, now - 1))}
          >
            Previous
          </Button>
          <span aria-live="polite">
            Page {page} of {pages}
          </span>
          <Button
            size="sm"
            aria-disabled={page >= pages}
            onClick={() => setPage((now) => Math.min(pages, now + 1))}
          >
            Next
          </Button>
        </div>
      )}
      <p className="text-xs text-muted" aria-live="polite">
        {chosen.length} chosen, at most {MAX_DOCUMENTS}
      </p>
      {chosen.length > 0 && (
        <Button size="sm" onClick={() => onChange([])}>
          Clear the choice
        </Button>
      )}
    </fieldset>
  );
}

/** New files and pasted text go to the project's documents; the node only ever holds ids. */
function AddDocuments({
  projectId,
  onStored,
}: {
  projectId: string;
  onStored: (ids: string[]) => void;
}) {
  const [text, setText] = useState("");
  const [name, setName] = useState("pasted-text");
  const [pasting, setPasting] = useState(false);
  const upload = useUpload(projectId, (ids) => {
    if (pasting) setText("");
    setPasting(false);
    onStored(ids);
  });
  const busy = upload.state.phase === "uploading";
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <h3 className="text-xs font-medium">Add documents</h3>
      <UploadZone
        compact
        multiple
        zip
        disabled={busy}
        submitLabel="Upload"
        onSubmit={(selection) => {
          setPasting(false);
          upload.start(selection);
        }}
      />
      <details className="text-13">
        <summary className="cursor-pointer">Paste text</summary>
        <div className="mt-2 flex flex-col gap-2">
          <Field label="Text">
            <Textarea
              rows={5}
              className="w-full"
              value={text}
              onChange={(event) => setText(event.target.value)}
            />
          </Field>
          <Field label="Name of the file">
            <Input
              className="w-full"
              maxLength={100}
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          </Field>
          <Button
            size="sm"
            disabled={busy || text.trim() === ""}
            onClick={() => {
              const base = name.trim().replace(/[/\\]/g, "-") || "pasted-text";
              setPasting(true);
              upload.start({
                kind: "file",
                file: new File([text], `${base}.txt`, { type: "text/plain" }),
              });
            }}
          >
            Add as a text file
          </Button>
        </div>
      </details>
      <UploadStatus
        state={upload.state}
        onCancel={upload.cancel}
        onRetry={upload.retry}
        onDismiss={upload.reset}
      />
    </div>
  );
}

export function SourceForm({ nodeId, config, onChange }: NodeConfigProps) {
  const { store } = useBuilder();
  const projectId = useStore(store, (s) => s.projectId);
  const mode = config.mode === "documents" ? "documents" : "project";
  const chosen = (config.document_ids as string[] | undefined) ?? [];
  const choose = (ids: string[]) =>
    onChange({ mode: "documents", document_ids: ids });

  return (
    <div className="flex min-w-0 flex-col gap-3">
      <ProjectField />
      {projectId === null ? (
        <p className="text-13">
          Choose a project to pick documents. A run needs one.
        </p>
      ) : (
        <>
          <fieldset className="flex flex-col gap-1">
            <legend className="text-xs font-medium">What is searched</legend>
            {(
              [
                ["project", "All project documents"],
                ["documents", "Chosen documents"],
              ] as const
            ).map(([value, label]) => (
              <label key={value} className="flex items-center gap-2 text-13">
                <input
                  type="radio"
                  name={`source-${nodeId}`}
                  className="size-4 cursor-pointer accent-accent"
                  checked={mode === value}
                  onChange={() =>
                    onChange({
                      mode: value,
                      document_ids: value === "project" ? [] : chosen,
                    })
                  }
                />
                {label}
              </label>
            ))}
          </fieldset>
          {mode === "documents" && chosen.length === 0 && (
            <p className="text-13 text-danger" role="status">
              Choose at least one document, or use all project documents. The
              pipeline cannot be saved until then.
            </p>
          )}
          {mode === "documents" && (
            <DocumentList
              key={`list-${projectId}`}
              projectId={projectId}
              chosen={chosen}
              onChange={choose}
            />
          )}
          <AddDocuments
            key={`add-${projectId}`}
            projectId={projectId}
            onStored={(ids) => {
              // The graph may not change, but what the check reads of the project did.
              store.getState().checkAgain();
              // Read now: the choice may have changed while the upload ran.
              const now = store
                .getState()
                .nodes.find((n) => n.id === nodeId)?.data.config;
              if (now?.mode !== "documents") return;
              const before = (now.document_ids as string[] | undefined) ?? [];
              choose(
                [...new Set([...before, ...ids])].slice(0, MAX_DOCUMENTS),
              );
            }}
          />
        </>
      )}
    </div>
  );
}
