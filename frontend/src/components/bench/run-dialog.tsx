"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Select } from "@/components/ui/field";
import { ErrorState, LoadingState } from "@/components/states";
import { $api, toApiError } from "@/lib/api/client";
import type { BenchmarkSummary, Project, SweepSpec } from "@/lib/api/types";

const CHUNKERS = ["fixed", "recursive", "sentence", "heading_based"];

/**
 * The sweep of each preset. No preset uses an LLM reranker: it would spend the daily model cap.
 * `Quick` sends no sweep, so the server's default runs. The contract marks every field with a
 * default as required; the server fills the ones left out, hence the cast.
 */
export const PRESETS = {
  quick: {
    label: "Quick",
    hint: "Recursive 512/50 with semantic, keyword and hybrid search, no reranker: 3 configurations.",
    sweep: undefined,
  },
  chunkers: {
    label: "Chunkers",
    hint: "Fixed, recursive, sentence and heading-based chunks at 512/50, each with semantic, keyword and hybrid search, no reranker: 12 configurations.",
    sweep: {
      name: "chunkers",
      chunkers: CHUNKERS.map((method) => ({
        method,
        chunk_size: 512,
        overlap: 50,
      })),
      retrievers: ["semantic", "keyword", "hybrid"].map((name) => ({ name })),
      rerankers: [{ name: "none" }],
    } as unknown as SweepSpec,
  },
} as const;

type Preset = keyof typeof PRESETS;

function RunForm({
  projects,
  projectsNote,
  initialProject,
  onCancel,
  onStarted,
}: {
  projects: Project[];
  projectsNote?: string;
  initialProject: string;
  onCancel: () => void;
  onStarted: (run: BenchmarkSummary) => void;
}) {
  const [projectId, setProjectId] = useState(initialProject);
  const [datasetId, setDatasetId] = useState("");
  const [preset, setPreset] = useState<Preset>("quick");
  const [name, setName] = useState("");
  // The project's datasets and those without a project: both can be run against it.
  const datasets = $api.useQuery("get", "/api/v1/datasets", {
    params: {
      query: {
        project_id: projectId,
        include_unassigned: true,
        per_page: 100,
      },
    },
  });
  const start = $api.useMutation(
    "post",
    "/api/v1/projects/{project_id}/benchmarks",
    { meta: { silent: true }, onSuccess: onStarted },
  );

  const usable = datasets.data?.items ?? [];
  const cut =
    datasets.data && datasets.data.total > usable.length
      ? `Only ${usable.length} of ${datasets.data.total} datasets are listed: this project's first, then those without a project.`
      : null;
  const dataset = usable.find((d) => d.id === datasetId) ?? usable[0];

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!dataset || start.isPending) return;
    start.mutate({
      params: { path: { project_id: projectId } },
      body: {
        dataset_id: dataset.id,
        name: name.trim() || null,
        sweep: PRESETS[preset].sweep,
      },
    });
  };

  return (
    <form onSubmit={submit} className="flex flex-col gap-3">
      <Field label="Project" hint={projectsNote} required>
        <Select
          value={projectId}
          onChange={(event) => {
            setProjectId(event.target.value);
            setDatasetId("");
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
      {datasets.isError ? (
        <ErrorState error={datasets.error} onRetry={() => datasets.refetch()} />
      ) : !datasets.data ? (
        <LoadingState label="Loading datasets" />
      ) : !dataset ? (
        <div className="flex flex-col gap-1">
          <p>
            This project has no dataset.{" "}
            <Link className="link" href="/datasets">
              Import or generate one
            </Link>
            .
          </p>
          {cut && <p className="text-xs text-muted">{cut}</p>}
        </div>
      ) : (
        <div className="flex flex-col gap-1">
          <Field label="Dataset" required>
            <Select
              value={dataset.id}
              onChange={(event) => setDatasetId(event.target.value)}
            >
              {usable.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name} ({d.source}, {d.item_count} items)
                </option>
              ))}
            </Select>
          </Field>
          <p className="text-xs text-muted">
            Dataset source: <Badge>{dataset.source}</Badge>
            {cut ? ` ${cut}` : ""}
          </p>
        </div>
      )}
      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-xs font-medium">Sweep</legend>
        {(Object.keys(PRESETS) as Preset[]).map((key) => (
          <label key={key} className="flex cursor-pointer items-start gap-2">
            <input
              type="radio"
              name="preset"
              className="mt-1 size-4 shrink-0 accent-accent"
              checked={preset === key}
              onChange={() => setPreset(key)}
            />
            <span>
              <span className="font-medium">{PRESETS[key].label}</span>
              <span className="block text-xs text-muted">
                {PRESETS[key].hint}
              </span>
            </span>
          </label>
        ))}
      </fieldset>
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
          disabled={!dataset}
        >
          Run benchmark
        </Button>
      </div>
    </form>
  );
}

export function RunDialog({
  open,
  onOpenChange,
  ...form
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projects: Project[];
  projectsNote?: string;
  initialProject: string;
  onStarted: (run: BenchmarkSummary) => void;
}) {
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="Run a benchmark"
      description="Indexes the project's ready documents for each configuration and scores it against a dataset."
    >
      <RunForm {...form} onCancel={() => onOpenChange(false)} />
    </Dialog>
  );
}
