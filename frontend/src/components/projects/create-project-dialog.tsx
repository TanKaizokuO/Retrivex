"use client";

import { useRouter } from "next/navigation";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";

import { useRefreshProjects } from "@/components/projects/use-project-actions";
import { ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Textarea } from "@/components/ui/field";
import { toast } from "@/components/ui/toast";
import { $api, toApiError } from "@/lib/api/client";
import type { Project, ProjectTemplate, TemplateId } from "@/lib/api/types";

export interface CreateProjectDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** What to do with the new project; without it, it is opened. */
  onCreated?: (project: Project) => void;
}

const NAME_LIMIT = 255;

export function CreateProjectDialog(props: CreateProjectDialogProps) {
  return (
    <Dialog
      open={props.open}
      onOpenChange={props.onOpenChange}
      title="New project"
    >
      {/* Unmounted when the dialog closes, so every opening starts clean. */}
      <CreateProjectForm {...props} />
    </Dialog>
  );
}

function settingsOf(template: ProjectTemplate): string | null {
  const chunking = template.chunking;
  if (!chunking) return null;
  return `${chunking.method}, ${chunking.chunk_size} characters, ${chunking.overlap} overlap`;
}

function CreateProjectForm({
  onOpenChange,
  onCreated,
}: CreateProjectDialogProps) {
  const router = useRouter();
  const refresh = useRefreshProjects();
  const group = useId();
  const [step, setStep] = useState<1 | 2>(1);
  const [template, setTemplate] = useState<TemplateId>("blank");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [nameError, setNameError] = useState<string>();
  const nameRef = useRef<HTMLInputElement>(null);

  const templates = $api.useQuery("get", "/api/v1/projects/templates");
  const create = $api.useMutation("post", "/api/v1/projects", {
    meta: { silent: true },
    onSuccess: () => {
      toast.success("Project created");
      return refresh();
    },
  });

  useEffect(() => {
    if (step === 2) nameRef.current?.focus();
  }, [step]);

  const next = (event: FormEvent) => {
    event.preventDefault();
    setStep(2);
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (create.isPending) return;
    const trimmed = name.trim();
    const problem = !trimmed
      ? "Enter a name"
      : [...trimmed].length > NAME_LIMIT
        ? `Use ${NAME_LIMIT} characters or fewer`
        : undefined;
    setNameError(problem);
    if (problem) {
      nameRef.current?.focus();
      return;
    }
    create.mutate(
      {
        body: {
          name: trimmed,
          description: description.trim() || null,
          template,
        },
      },
      {
        // Only while the dialog is still there: one closed by then must not move the user.
        onSuccess: (project) => {
          onOpenChange(false);
          if (onCreated) onCreated(project);
          else router.push(`/projects/${project.id}`);
        },
      },
    );
  };

  if (step === 1) {
    return (
      <form onSubmit={next} className="flex flex-col gap-4">
        <p className="text-muted">Step 1 of 2: choose a template.</p>
        {templates.data ? (
          <fieldset className="flex flex-col gap-2">
            <legend className="sr-only">Template</legend>
            {templates.data.map((option) => (
              <label
                key={option.id}
                className="flex cursor-pointer items-start gap-2 rounded-sm border border-border p-2 has-checked:border-accent has-checked:bg-accent-soft"
              >
                <input
                  type="radio"
                  name={group}
                  value={option.id}
                  checked={template === option.id}
                  onChange={() => setTemplate(option.id)}
                  className="mt-1 shrink-0 accent-accent"
                />
                <span className="flex min-w-0 flex-col">
                  <span className="font-medium">{option.name}</span>
                  <span className="text-13">{option.description}</span>
                  {option.chunking ? (
                    <span className="font-mono text-xs text-muted">
                      {settingsOf(option)}
                    </span>
                  ) : null}
                </span>
              </label>
            ))}
          </fieldset>
        ) : templates.isError ? (
          <ErrorState
            error={templates.error}
            onRetry={() => void templates.refetch()}
          />
        ) : (
          <LoadingState label="Loading templates" />
        )}
        <div className="flex flex-wrap justify-end gap-2">
          <Button onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={!templates.data}>
            Next
          </Button>
        </div>
      </form>
    );
  }

  const failure = create.error ? toApiError(create.error) : null;
  return (
    <form onSubmit={submit} noValidate className="flex flex-col gap-4">
      <p className="text-muted">Step 2 of 2: name the project.</p>
      <Field label="Name" required error={nameError}>
        <Input
          ref={nameRef}
          value={name}
          autoComplete="off"
          onChange={(event) => {
            setName(event.target.value);
            setNameError(undefined);
          }}
        />
      </Field>
      <Field label="Description">
        <Textarea
          value={description}
          onChange={(event) => setDescription(event.target.value)}
        />
      </Field>
      {failure ? (
        <div role="alert" className="rounded-sm bg-danger-soft p-2 text-danger">
          <p className="wrap-anywhere">{failure.message}</p>
          {failure.requestId ? (
            <p className="font-mono text-xs break-all">
              Request ID: {failure.requestId}
            </p>
          ) : null}
        </div>
      ) : null}
      <div className="flex flex-wrap justify-end gap-2">
        <Button
          onClick={() => {
            create.reset();
            setStep(1);
          }}
        >
          Back
        </Button>
        <Button type="submit" variant="primary" loading={create.isPending}>
          Create project
        </Button>
      </div>
    </form>
  );
}
