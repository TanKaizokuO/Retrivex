"use client";

import { useMutation } from "@tanstack/react-query";
import { useEffect, useRef, useState, type FormEvent } from "react";

import { unresolvedMessage } from "@/components/datasets/source-badge";
import { Button, LinkButton } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Select } from "@/components/ui/field";
import { toApiError } from "@/lib/api/client";
import type { DatasetDetail, Project } from "@/lib/api/types";
import { uploadFiles } from "@/lib/api/upload";

export const MAX_IMPORT_BYTES = 10 * 1024 * 1024;

function ImportForm({
  projects,
  projectsNote,
  initialProject,
  onImported,
  onAborted,
  onCancel,
}: {
  projects: Project[];
  projectsNote?: string;
  initialProject: string;
  onImported: (dataset: DatasetDetail) => void;
  /** The server may have stored the dataset before the upload was cut. */
  onAborted?: () => void;
  onCancel: () => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [projectId, setProjectId] = useState(initialProject);
  // The upload that is out. `isPending` lags a fast second submit.
  const sending = useRef<AbortController | null>(null);
  // Closing the form, by any way, cancels it.
  useEffect(() => () => sending.current?.abort(), []);
  const upload = useMutation({
    mutationFn: ({ chosen, signal }: { chosen: File; signal: AbortSignal }) =>
      uploadFiles("/api/v1/datasets/import", "file", [chosen], {
        fields: {
          name: name.trim(),
          description: description.trim() || null,
          project_id: projectId || null,
        },
        signal,
      }),
    meta: { silent: true },
    // These run even after the form is gone.
    onSuccess: (dataset, { signal }) => {
      if (!signal.aborted) onImported(dataset);
    },
    onError: (_error, { signal }) => {
      if (signal.aborted) onAborted?.();
    },
    onSettled: () => {
      sending.current = null;
    },
  });
  const tooLarge = file !== null && file.size > MAX_IMPORT_BYTES;
  const missed = upload.data?.unresolved?.length ?? 0;

  if (upload.data && missed > 0) {
    return (
      <div role="status" className="flex flex-col gap-3">
        <p>
          Imported {upload.data.item_count}{" "}
          {upload.data.item_count === 1 ? "item" : "items"}.{" "}
          {unresolvedMessage(missed)}
        </p>
        <div>
          <LinkButton variant="primary" href={`/datasets/${upload.data.id}`}>
            Open the dataset
          </LinkButton>
        </div>
      </div>
    );
  }

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (file && !tooLarge && name.trim() && !sending.current) {
      sending.current = new AbortController();
      upload.mutate({ chosen: file, signal: sending.current.signal });
    }
  };

  return (
    <form onSubmit={submit} className="flex flex-col gap-3">
      <Field
        label="JSONL file"
        required
        hint="One item per line: id, group, question, answer, evidence, doc, source. At most 10 MB."
        error={tooLarge ? "The file is larger than 10 MB." : undefined}
      >
        <Input
          type="file"
          accept=".jsonl,application/jsonl,application/x-ndjson"
          className="py-1"
          disabled={upload.isPending}
          onChange={(event) => {
            const chosen = event.target.files?.[0] ?? null;
            setFile(chosen);
            upload.reset();
            if (chosen && !name) {
              setName(chosen.name.replace(/\.jsonl$/i, "").slice(0, 255));
            }
          }}
        />
      </Field>
      <Field label="Name" required>
        <Input
          value={name}
          maxLength={255}
          onChange={(event) => setName(event.target.value)}
        />
      </Field>
      <Field label="Description">
        <Input
          value={description}
          onChange={(event) => setDescription(event.target.value)}
        />
      </Field>
      <Field
        label="Project"
        hint={[
          "With a project, evidence quotes are checked against its documents now.",
          projectsNote,
        ]
          .filter(Boolean)
          .join(" ")}
      >
        <Select
          value={projectId}
          onChange={(event) => setProjectId(event.target.value)}
        >
          <option value="">No project</option>
          {projects.map((project) => (
            <option key={project.id} value={project.id}>
              {project.name}
            </option>
          ))}
        </Select>
      </Field>
      {upload.isError && (
        <p
          role="alert"
          className="rounded-sm bg-danger-soft p-2 break-words text-danger"
        >
          {toApiError(upload.error).message}
        </p>
      )}
      <div className="flex flex-wrap justify-end gap-2">
        <Button onClick={onCancel}>Cancel</Button>
        <Button
          type="submit"
          variant="primary"
          loading={upload.isPending}
          disabled={!file || tooLarge || !name.trim()}
        >
          Import
        </Button>
      </div>
    </form>
  );
}

export function ImportDialog({
  open,
  onOpenChange,
  ...form
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projects: Project[];
  projectsNote?: string;
  initialProject: string;
  onImported: (dataset: DatasetDetail) => void;
  onAborted?: () => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange} title="Import a dataset">
      <ImportForm {...form} onCancel={() => onOpenChange(false)} />
    </Dialog>
  );
}
