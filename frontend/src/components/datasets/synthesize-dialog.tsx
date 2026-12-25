"use client";

import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Select } from "@/components/ui/field";
import { $api, toApiError } from "@/lib/api/client";
import type { Project } from "@/lib/api/types";

type Mode = "auto" | "offline" | "llm";

function SynthesizeForm({
  projects,
  projectsNote,
  initialProject,
  onStarted,
  onCancel,
}: {
  projects: Project[];
  projectsNote?: string;
  initialProject: string;
  onStarted: (jobId: string) => void;
  onCancel: () => void;
}) {
  const [projectId, setProjectId] = useState(initialProject);
  const [count, setCount] = useState("20");
  const [mode, setMode] = useState<Mode>("auto");
  const [name, setName] = useState("");
  const start = $api.useMutation(
    "post",
    "/api/v1/projects/{project_id}/datasets/synthesize",
    { meta: { silent: true }, onSuccess: (job) => onStarted(job.job_id) },
  );
  const n = Number(count);
  const valid = Number.isInteger(n) && n >= 1 && n <= 200;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!valid || !projectId || start.isPending) return;
    start.mutate({
      params: { path: { project_id: projectId } },
      body: { n, mode, name: name.trim() || null },
    });
  };

  return (
    <form onSubmit={submit} noValidate className="flex flex-col gap-3">
      <Field label="Project" hint={projectsNote} required>
        <Select
          value={projectId}
          onChange={(event) => {
            setProjectId(event.target.value);
            start.reset();
          }}
        >
          {projects.map((project) => (
            <option key={project.id} value={project.id}>
              {project.name}
            </option>
          ))}
        </Select>
      </Field>
      <Field
        label="Number of questions"
        required
        error={valid ? undefined : "Choose a whole number from 1 to 200."}
      >
        <Input
          type="number"
          inputMode="numeric"
          min={1}
          max={200}
          value={count}
          onChange={(event) => setCount(event.target.value)}
        />
      </Field>
      <Field
        label="Generator"
        hint="Automatic uses the language model only when a real provider is configured. A model call counts against your daily limit."
      >
        <Select
          value={mode}
          onChange={(event) => setMode(event.target.value as Mode)}
        >
          <option value="auto">Automatic</option>
          <option value="offline">Offline (no model)</option>
          <option value="llm">Configured language model</option>
        </Select>
      </Field>
      <Field label="Name" hint="Optional">
        <Input
          value={name}
          maxLength={255}
          onChange={(event) => setName(event.target.value)}
        />
      </Field>
      {start.isError && (
        <p
          role="alert"
          className="rounded-sm bg-danger-soft p-2 break-words text-danger"
        >
          {toApiError(start.error).message}
        </p>
      )}
      <div className="flex flex-wrap justify-end gap-2">
        <Button onClick={onCancel}>Cancel</Button>
        <Button
          type="submit"
          variant="primary"
          loading={start.isPending}
          disabled={!valid || !projectId}
        >
          Generate
        </Button>
      </div>
    </form>
  );
}

export function SynthesizeDialog({
  open,
  onOpenChange,
  ...form
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projects: Project[];
  projectsNote?: string;
  initialProject: string;
  onStarted: (jobId: string) => void;
}) {
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="Generate from documents"
      description="Writes questions with evidence quotes from a project's processed documents. Review them before trusting a score."
    >
      <SynthesizeForm {...form} onCancel={() => onOpenChange(false)} />
    </Dialog>
  );
}
