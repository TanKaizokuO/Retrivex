"use client";

import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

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
  initialProject,
  onImported,
  onCancel,
}: {
  projects: Project[];
  initialProject: string;
  onImported: (dataset: DatasetDetail) => void;
  onCancel: () => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [projectId, setProjectId] = useState(initialProject);
  const upload = useMutation({
    mutationFn: (chosen: File) =>
      uploadFiles("/api/v1/datasets/import", "file", [chosen], {
        fields: {
          name: name.trim(),
          description: description.trim() || null,
          project_id: projectId || null,
        },
      }),
    meta: { silent: true },
    onSuccess: onImported,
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
    if (file && !tooLarge && name.trim() && !upload.isPending) {
      upload.mutate(file);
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
        hint="With a project, evidence quotes are checked against its documents now."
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
  initialProject: string;
  onImported: (dataset: DatasetDetail) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange} title="Import a dataset">
      <ImportForm {...form} onCancel={() => onOpenChange(false)} />
    </Dialog>
  );
}
