"use client";

import { useState, type FormEvent } from "react";

import { JobProgress } from "@/components/job-progress";
import { LookupFailed } from "@/components/project/lookup-failed";
import { useProjectJob } from "@/components/project/use-project-job";
import { useRefreshProjects } from "@/components/projects/use-project-actions";
import { ProviderBadge } from "@/components/provider-badge";
import { ErrorState, LoadingState } from "@/components/states";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Checkbox, Field, Input, Select } from "@/components/ui/field";
import { Table, Td, Th } from "@/components/ui/table";
import { $api, toApiError } from "@/lib/api/client";
import type { ApiError } from "@/lib/api/errors";
import { isChunkRunResult, type ChunkRunFile } from "@/lib/api/job-results";
import type { ProjectDetail, Vocabulary } from "@/lib/api/types";
import { formatCount } from "@/lib/format";
import type { FinishedJob } from "@/lib/sse";

const KINDS = ["project.chunk"] as const;
/** The API's limits (`ChunkConfig`). */
const MIN_SIZE = 32;
const MAX_SIZE = 8192;
const RESULT_ROWS = 100;
/** What the API uses for a setting that the form has no field for and that is not sent. */
const DEFAULTS: Record<string, unknown> = {
  min_chunk_size: 100,
  threshold: 0.5,
  threshold_percentile: 90,
  window_size: 0,
  window_overlap: 0,
  base_method: "recursive",
};
const FIELDS = ["method", "chunk_size", "overlap"];

/** The chunking settings stored on the project; other keys are kept and sent back. */
interface Stored extends Record<string, unknown> {
  method: string;
  chunk_size: number;
  overlap: number;
}

function storedChunking(config: Record<string, unknown>): Stored | null {
  const value = config.chunking as Partial<Stored> | null | undefined;
  return typeof value?.method === "string" &&
    typeof value.chunk_size === "number" &&
    typeof value.overlap === "number"
    ? (value as Stored)
    : null;
}

/** The saved settings without a field that a run would send and that are not the default. */
function otherSettings(config: Stored): string {
  const others = Object.entries(config)
    .filter(
      ([key, value]) =>
        !FIELDS.includes(key) && value !== null && value !== DEFAULTS[key],
    )
    .map(([key, value]) => `${key.replaceAll("_", " ")} ${String(value)}`);
  return others.length > 0 ? ` (also ${others.join(", ")})` : "";
}

/** A whole number from a text field, or null. */
function whole(text: string): number | null {
  return /^\s*\d+\s*$/.test(text) ? Number(text) : null;
}

const FILE_RESULTS: Record<ChunkRunFile["status"], string> = {
  done: "Chunked",
  skipped: "Unchanged",
  extraction_failed: "Text extraction failed",
  chunking_failed: "Chunking failed",
};

const failedFile = (file: ChunkRunFile) =>
  (file.status !== "done" && file.status !== "skipped") ||
  Boolean(file.context_failures);

const plural = (count: number, one: string) =>
  `${count.toLocaleString("en-US")} ${one}${count === 1 ? "" : "s"}`;

/** What a finished run did, with the files that had problems first. */
function RunResult({
  job,
  onDismiss,
}: {
  job: FinishedJob;
  onDismiss: () => void;
}) {
  const result = isChunkRunResult(job.result) ? job.result : null;
  const files = result
    ? [...result.files].sort(
        (a, b) => Number(failedFile(b)) - Number(failedFile(a)),
      )
    : [];
  const count = (status: ChunkRunFile["status"]) =>
    files.filter((file) => file.status === status).length;
  const failures = files.filter(failedFile).length;
  const title =
    job.status === "failed"
      ? "Chunking failed"
      : job.status === "cancelled"
        ? "Chunking was cancelled"
        : result?.status === "partial" || failures > 0
          ? "Chunking finished with problems"
          : "Chunking finished";

  return (
    <div
      role={job.status === "failed" ? "alert" : "status"}
      className="flex min-w-0 flex-col gap-2"
    >
      <p className="flex flex-wrap items-center gap-2 font-medium">
        {title}
        <StatusBadge status={result?.status ?? job.status} />
        {result ? <ProviderBadge provider={result.provider} /> : null}
      </p>
      {job.error ? (
        <p className="wrap-anywhere text-danger">{job.error}</p>
      ) : null}
      {result ? (
        <>
          <p>
            {plural(result.total_chunks, "chunk")},{" "}
            {result.embedded_chunks.toLocaleString("en-US")} embedded.{" "}
            {plural(count("done"), "file")} chunked, {count("skipped")}{" "}
            unchanged, {failures} with problems.
          </p>
          {result.embedding.failed > 0 ? (
            <p className="wrap-anywhere text-warn">
              {plural(result.embedding.failed, "chunk")} could not be embedded
              {result.embedding.failures[0]
                ? `: ${result.embedding.failures[0].error}`
                : ""}
              . Run chunking again to embed them.
            </p>
          ) : null}
          {result.truncated_chunks ? (
            <p className="text-warn">
              {plural(result.truncated_chunks, "chunk")} are longer than the
              embedding model reads; only their start is searched by meaning.
            </p>
          ) : null}
          <Table aria-label="Chunking result by file">
            <thead>
              <tr>
                <Th>File</Th>
                <Th numeric>Chunks</Th>
                <Th>Result</Th>
              </tr>
            </thead>
            <tbody>
              {files.slice(0, RESULT_ROWS).map((file, index) => (
                <tr key={index}>
                  <Td className="min-w-32 wrap-anywhere">
                    {file.filename}
                    {file.error ? (
                      <span className="block text-xs text-danger">
                        {file.error}
                      </span>
                    ) : null}
                    {file.context_failures ? (
                      <span className="block text-xs text-warn">
                        {plural(file.context_failures, "chunk")} without context
                      </span>
                    ) : null}
                  </Td>
                  <Td numeric>{formatCount(file.chunks)}</Td>
                  <Td>{FILE_RESULTS[file.status] ?? file.status}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
          {files.length > RESULT_ROWS ? (
            <p className="text-xs text-muted">
              And {files.length - RESULT_ROWS} more files without problems or
              further down the list.
            </p>
          ) : null}
        </>
      ) : null}
      <Button size="sm" variant="ghost" className="self-start" onClick={onDismiss}>
        Dismiss
      </Button>
    </div>
  );
}

function Embedded({ projectId }: { projectId: string }) {
  const status = $api.useQuery(
    "get",
    "/api/v1/projects/{project_id}/chunk-status",
    { params: { path: { project_id: projectId } } },
  );
  if (!status.data) {
    return status.isError ? (
      <p className="text-muted">
        Embedding status is not available.{" "}
        <button
          type="button"
          className="link cursor-pointer"
          onClick={() => void status.refetch()}
        >
          Retry
        </button>
      </p>
    ) : (
      <p className="text-muted">Checking the embeddings</p>
    );
  }
  const { embedded_chunks, total_chunks, embedding_model } = status.data;
  return total_chunks === 0 ? (
    <p className="text-muted">No chunks yet.</p>
  ) : (
    <p className="text-muted wrap-anywhere">
      <span className="font-mono">
        {embedded_chunks.toLocaleString("en-US")} of{" "}
        {total_chunks.toLocaleString("en-US")}
      </span>{" "}
      chunks are embedded with{" "}
      <span className="font-mono">{embedding_model}</span>.
    </p>
  );
}

function ChunkForm({
  project,
  vocabulary,
}: {
  project: ProjectDetail;
  vocabulary: Vocabulary;
}) {
  const refresh = useRefreshProjects();
  const run = useProjectJob(project.id, KINDS);
  const start = $api.useMutation("post", "/api/v1/projects/{project_id}/chunk", {
    meta: { silent: true },
  });
  // What the user chose; null is "what the project has", which may still change.
  const [typed, setTyped] = useState<{
    method?: string;
    size?: string;
    overlap?: string;
    model?: string;
    /** The recommended settings were taken over. */
    recommended?: boolean;
  }>({});
  const [force, setForce] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [refused, setRefused] = useState<ApiError | null>(null);

  const current = storedChunking(project.corpus_config);
  const storedModel =
    typeof project.corpus_config.embedding_model === "string"
      ? project.corpus_config.embedding_model
      : null;
  const fallback = vocabulary.defaults;
  const method = typed.method ?? current?.method ?? "recursive";
  const size = typed.size ?? String(current?.chunk_size ?? fallback.chunk_size);
  const overlap = typed.overlap ?? String(current?.overlap ?? fallback.overlap);
  const model =
    typed.model ?? storedModel ?? String(fallback.embedding_model ?? "");

  const methods = (vocabulary.stages.chunking ?? []).filter(
    (technique) => technique.origin === "registry",
  );
  const models = (vocabulary.stages.embedding ?? []).filter(
    (technique) =>
      technique.origin === "registry" &&
      (technique.available || technique.id === model),
  );
  const label = (id: string) =>
    methods.find((technique) => technique.id === id)?.label ?? id;

  const sizeValue = whole(size);
  const overlapValue = whole(overlap);
  const sizeError =
    sizeValue === null || sizeValue < MIN_SIZE || sizeValue > MAX_SIZE
      ? `Use a whole number from ${MIN_SIZE} to ${MAX_SIZE}`
      : null;
  const overlapError =
    overlapValue === null
      ? "Use a whole number, 0 or more"
      : sizeValue !== null && !sizeError && overlapValue > sizeValue / 2
        ? `Use at most half the size (${Math.floor(sizeValue / 2)})`
        : null;

  const choices = project.analysis_result?.choices;
  const recommended = choices?.chunking;
  const recommendedModel = vocabulary.stages.embedding?.find(
    (t) => t.id === choices?.embedding_model && t.available,
  )?.id;
  const differsFromForm =
    recommended &&
    (recommended.method !== method ||
      recommended.chunk_size !== sizeValue ||
      recommended.overlap !== overlapValue ||
      (recommendedModel !== undefined && recommendedModel !== model));

  const archived = project.status === "archived";
  const blocked = archived
    ? "Unarchive to make changes."
    : project.total_files === 0
      ? "Upload files first."
      : project.unprocessed_files > 0
        ? "Wait until the files are processed."
        : null;

  // What the chunk rows say is stored; `current` is what a run was last asked for.
  const stored = project.chunk_settings;
  const chunked = stored.length > 0;
  const savedAsStored =
    current !== null &&
    stored.every(
      (group) =>
        group.method === current.method &&
        group.chunk_size === current.chunk_size &&
        group.overlap === current.overlap &&
        (group.base_method === null ||
          group.base_method === (current.base_method ?? DEFAULTS.base_method)),
    );
  const formAsStored = stored.every(
    (group) =>
      group.method === method &&
      group.chunk_size === sizeValue &&
      group.overlap === overlapValue,
  );
  // Equal values only prove equal chunks when the rows hold everything that shapes them.
  const unprovable =
    formAsStored && stored.some((group) => !group.fully_recorded);
  // Settings without a field go along only with the method they were saved for, and never with
  // recommended ones.
  const kept =
    current?.method === method && !typed.recommended ? current : null;

  const send = async () => {
    setRefused(null);
    try {
      const accepted = await start.mutateAsync({
        params: { path: { project_id: project.id } },
        body: {
          config: {
            ...kept,
            method,
            chunk_size: sizeValue,
            overlap: overlapValue,
          } as never, // the API fills in the fields that are not sent
          embedding_model: model || null,
          force,
        },
      });
      run.attach(accepted.job_id);
    } catch (error) {
      const failure = toApiError(error);
      const busy = failure.details.id;
      // Already running (another tab, a pipeline run): follow that job instead.
      if (failure.status === 409 && typeof busy === "string") {
        run.attach(busy, failure.message);
      } else {
        throw failure;
      }
    }
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (
      blocked ||
      sizeError ||
      overlapError ||
      run.job ||
      run.unknown ||
      start.isPending
    ) {
      return;
    }
    const changed =
      !chunked || !formAsStored || unprovable || storedModel !== model;
    if (project.total_chunks > 0 && changed) setConfirming(true);
    else send().catch((error) => setRefused(toApiError(error)));
  };

  const describe = (config: {
    method: string;
    base_method?: unknown;
    chunk_size: number;
    overlap: number;
  }) => {
    const base =
      config.method === "contextual" && typeof config.base_method === "string"
        ? ` on ${label(config.base_method)}`
        : "";
    return `${label(config.method)}${base}, ${config.chunk_size} characters, overlap ${config.overlap}`;
  };
  const asked = current ? describe(current) + otherSettings(current) : "";

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <div className="flex min-w-0 flex-col gap-1 text-13">
        {!chunked ? (
          <p className="wrap-anywhere">
            <span className="font-medium">Saved settings: </span>
            {asked || "none yet"}
          </p>
        ) : run.job ? (
          <p>
            <span className="font-medium">Current chunks: </span>
            being replaced by the running job
          </p>
        ) : (
          <>
            <p className="wrap-anywhere">
              <span className="font-medium">Current chunks: </span>
              {stored.length > 1
                ? "not all made with the same settings"
                : describe(stored[0]) +
                  (savedAsStored ? otherSettings(current) : "")}
            </p>
            {stored.length > 1 ? (
              <ul aria-label="Current chunks" className="list-disc pl-5">
                {stored.map((group) => (
                  <li key={describe(group)} className="wrap-anywhere">
                    {describe(group)}: {plural(group.files, "file")}
                  </li>
                ))}
              </ul>
            ) : null}
            {current && !savedAsStored ? (
              <p className="wrap-anywhere">
                <span className="font-medium">Last run asked for: </span>
                {asked}
              </p>
            ) : null}
          </>
        )}
        {recommended ? (
          <p className="flex flex-wrap items-center gap-2 wrap-anywhere">
            <span>
              <span className="font-medium">Recommended: </span>
              {describe(recommended)}
            </span>
            {differsFromForm ? (
              <Button
                size="sm"
                onClick={() =>
                  setTyped({
                    method: recommended.method,
                    size: String(recommended.chunk_size),
                    overlap: String(recommended.overlap),
                    model: recommendedModel,
                    recommended: true,
                  })
                }
              >
                Use recommended settings
              </Button>
            ) : null}
          </p>
        ) : null}
        <Embedded projectId={project.id} />
      </div>

      <form noValidate onSubmit={submit} className="flex min-w-0 flex-col gap-3">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Field label="Method">
            <Select
              value={method}
              onChange={(e) => setTyped({ ...typed, method: e.target.value })}
            >
              {methods.map((technique) => (
                <option
                  key={technique.id}
                  value={technique.id}
                  disabled={!technique.available}
                >
                  {technique.label}
                  {technique.available
                    ? technique.needs_llm
                      ? " (uses the model)"
                      : ""
                    : ` (unavailable${technique.reason ? `: ${technique.reason}` : ""})`}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Chunk size (characters)" error={sizeError}>
            <Input
              type="number"
              inputMode="numeric"
              min={MIN_SIZE}
              max={MAX_SIZE}
              value={size}
              onChange={(e) => setTyped({ ...typed, size: e.target.value })}
            />
          </Field>
          <Field label="Overlap (characters)" error={overlapError}>
            <Input
              type="number"
              inputMode="numeric"
              min={0}
              value={overlap}
              onChange={(e) => setTyped({ ...typed, overlap: e.target.value })}
            />
          </Field>
          <Field label="Embedding model">
            <Select
              value={model}
              onChange={(e) => setTyped({ ...typed, model: e.target.value })}
            >
              {models.map((technique) => (
                <option
                  key={technique.id}
                  value={technique.id}
                  disabled={!technique.available}
                >
                  {technique.id}
                  {technique.available ? "" : " (unavailable)"}
                </option>
              ))}
            </Select>
          </Field>
        </div>
        <Field label="Re-chunk unchanged files">
          <Checkbox
            checked={force}
            onChange={(e) => setForce(e.target.checked)}
          />
        </Field>
        <div className="flex flex-wrap items-center gap-3">
          <Button
            type="submit"
            variant="primary"
            loading={start.isPending && !confirming}
            disabled={Boolean(
              blocked || sizeError || overlapError || run.job || run.unknown,
            )}
          >
            Run chunking
          </Button>
          {blocked ? (
            <p className="text-13 text-muted">{blocked}</p>
          ) : null}
        </div>
      </form>

      {run.unknown ? <LookupFailed onRetry={run.lookAgain} /> : null}

      {refused ? (
        <div role="alert" className="rounded-md bg-danger-soft p-3 text-danger">
          <p className="wrap-anywhere">{refused.message}</p>
          {refused.retryAfter !== null ? (
            <p>Try again in {refused.retryAfter} seconds.</p>
          ) : null}
          {refused.requestId ? (
            <p className="font-mono text-xs break-all">
              Request ID: {refused.requestId}
            </p>
          ) : null}
        </div>
      ) : null}

      {run.job ? (
        <div className="flex min-w-0 flex-col gap-1">
          {run.job.note ? (
            <p className="text-13 wrap-anywhere">{run.job.note}.</p>
          ) : null}
          <JobProgress
            key={run.job.id}
            jobId={run.job.id}
            label={run.job.note ? "Running job" : "Chunking"}
            onDone={(done) => {
              run.finish(done);
              void refresh();
            }}
          />
        </div>
      ) : null}
      {run.finished ? (
        <RunResult job={run.finished} onDismiss={run.dismiss} />
      ) : null}

      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Replace the chunks?"
        body={`This project has ${plural(project.total_chunks, "chunk")}. ${
          unprovable && storedModel === model
            ? "They do not record every setting, so this run may replace them."
            : "A run with these settings replaces them."
        }`}
        confirmLabel="Run chunking"
        onConfirm={send}
      />
    </div>
  );
}

/** Method, sizes and model, the run and what it did to each file. */
export function ChunkRunPanel({ project }: { project: ProjectDetail }) {
  const vocabulary = $api.useQuery(
    "get",
    "/api/v1/vocabulary",
    {},
    { staleTime: Infinity },
  );
  return (
    <Card title="Chunking">
      {vocabulary.data ? (
        <ChunkForm project={project} vocabulary={vocabulary.data} />
      ) : vocabulary.isError ? (
        <ErrorState
          error={vocabulary.error}
          onRetry={() => void vocabulary.refetch()}
        />
      ) : (
        <LoadingState label="Loading chunking settings" />
      )}
    </Card>
  );
}
