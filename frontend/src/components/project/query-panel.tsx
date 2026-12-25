"use client";

import { useMutation } from "@tanstack/react-query";
import { useRef, useState, type FormEvent, type KeyboardEvent } from "react";

import { QueryResults } from "@/components/project/query-results";
import { Refusal } from "@/components/project/refusal";
import { ProviderBadge } from "@/components/provider-badge";
import { ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  Checkbox,
  Field,
  Input,
  Select,
  Textarea,
} from "@/components/ui/field";
import { toast } from "@/components/ui/toast";
import { $api, api, toApiError } from "@/lib/api/client";
import { ApiError, isAbortError } from "@/lib/api/errors";
import type {
  Augmentation,
  EnrichedQuery,
  ProjectDetail,
  QueryRequest,
  Vocabulary,
} from "@/lib/api/types";
import {
  AUGMENTED,
  augmentationOptions,
  buildQuery,
  DEFAULT_ALPHA,
  DEFAULT_MMR_LAMBDA,
  DEFAULT_TOP_K,
  MAX_TOP_K,
  queryErrors,
  rerankOptions,
  RERANK_CANDIDATES,
  strategyOptions,
  toNumber,
  type Option,
  type QueryBody,
  type QueryForm,
} from "@/lib/query-options";

/** The API takes at most this many files in one filter. */
const MAX_FILTER_FILES = 200;

function options(choices: readonly Option[]) {
  return choices.map((choice) => (
    <option
      key={choice.value}
      value={choice.value}
      disabled={!choice.available}
    >
      {choice.label}
      {choice.available
        ? ""
        : ` (unavailable${choice.reason ? `: ${choice.reason}` : ""})`}
    </option>
  ));
}

/** The ticked files, id to name: a name is still needed once the file is gone. */
type Chosen = ReadonlyMap<string, string>;

/** All files of the project, or the ones ticked. `files` are those that can be searched. */
function FileFilter({
  files,
  chosen,
  onChange,
}: {
  files: ProjectDetail["files"];
  chosen: Chosen;
  onChange: (chosen: Chosen) => void;
}) {
  const toggle = (id: string, name: string, on: boolean) => {
    const next = new Map(chosen);
    if (on) next.set(id, name);
    else next.delete(id);
    onChange(next);
  };
  const searchable = new Set(files.map((file) => file.id));
  const sent = files.filter((file) => chosen.has(file.id)).length;
  const leftOut = [...chosen]
    .filter(([id]) => !searchable.has(id))
    .map(([, name]) => name);
  return (
    <div className="flex min-w-0 flex-col gap-1 text-13">
    <details className="min-w-0">
      <summary className="min-h-6 cursor-pointer font-medium">
        Search in:{" "}
        {chosen.size === 0
          ? "all files"
          : `${sent} of ${files.length} files`}
      </summary>
      {files.length > 0 ? (
      <fieldset className="mt-1 flex max-h-48 min-w-0 flex-col gap-1 overflow-y-auto rounded-md border border-border p-2">
        <legend className="sr-only">Files to search in</legend>
        {files.map((file) => (
          <label key={file.id} className="flex min-w-0 items-center gap-2">
            <Checkbox
              checked={chosen.has(file.id)}
              onChange={(e) =>
                toggle(file.id, file.original_filename, e.target.checked)
              }
            />
            <span className="min-w-0 wrap-anywhere">
              {file.original_filename}
            </span>
          </label>
        ))}
      </fieldset>
      ) : null}
      {chosen.size > 0 ? (
        <Button
          size="sm"
          variant="ghost"
          className="mt-1"
          onClick={() => onChange(new Map())}
        >
          Search all files
        </Button>
      ) : null}
    </details>
      {leftOut.length > 0 ? (
        <p className="text-warn wrap-anywhere">
          Left out, because removed or not ready: {leftOut.join(", ")}.
        </p>
      ) : null}
    </div>
  );
}

function QueryBox({
  project,
  vocabulary,
}: {
  project: ProjectDetail;
  vocabulary: Vocabulary;
}) {
  const methods = $api.useQuery(
    "get",
    "/api/v1/rerank/methods",
    {},
    { staleTime: Infinity },
  );
  const [query, setQuery] = useState("");
  const [method, setMethod] = useState("hybrid");
  const [augmentation, setAugmentation] = useState<Augmentation | "">("");
  const [topK, setTopK] = useState(String(DEFAULT_TOP_K));
  const [alpha, setAlpha] = useState(String(DEFAULT_ALPHA));
  const [mmrLambda, setMmrLambda] = useState(String(DEFAULT_MMR_LAMBDA));
  const [rerank, setRerank] = useState("");
  const [chosen, setChosen] = useState<Chosen>(new Map());
  // Kept here: a new question, a failed one or a refetch leaves the last answer on screen.
  const [answer, setAnswer] = useState<EnrichedQuery | null>(null);
  const [refused, setRefused] = useState<ApiError | null>(null);
  const running = useRef<AbortController | null>(null);

  // Only the callbacks of the latest `mutate` run, so a late answer replaces nothing.
  const ask = useMutation({
    mutationFn: async (sent: { body: QueryBody; signal: AbortSignal }) => {
      const { data } = await api.POST(
        "/api/v1/projects/{project_id}/query/enriched",
        {
          params: { path: { project_id: project.id } },
          body: sent.body as QueryRequest,
          signal: sent.signal,
        },
      );
      return data as EnrichedQuery;
    },
    meta: { silent: true },
  });

  const strategies = strategyOptions(vocabulary);
  const rewrites = augmentationOptions(vocabulary);
  const rerankers = rerankOptions(methods.data?.methods ?? []);
  const reranker = rerankers.find((option) => option.value === rerank);
  const files = project.files.filter((file) => file.status === "ready");
  const documentIds = files
    .filter((file) => chosen.has(file.id))
    .map((file) => file.id);
  const own = AUGMENTED[method];
  const rewriteReason = rewrites.some((option) => option.available)
    ? null
    : (rewrites[0]?.reason ?? "No rewrite is available");

  const form: QueryForm = {
    query,
    method,
    augmentation: augmentation || null,
    topK: toNumber(topK),
    alpha: toNumber(alpha),
    mmrLambda: toNumber(mmrLambda),
    rerank: reranker
      ? { method: reranker.value, reorders: reranker.reorders }
      : null,
    documentIds,
  };
  const errors = queryErrors(form);
  const blocked =
    project.total_chunks === 0
      ? "Chunk the files first: there is nothing to search yet."
      : chosen.size > 0 && documentIds.length === 0
        ? "None of the chosen files can be searched. Choose files again or search all files."
        : documentIds.length > MAX_FILTER_FILES
          ? `Choose at most ${MAX_FILTER_FILES} files, or search all files.`
          : null;
  const body = blocked ? null : buildQuery(form);
  const usesModel =
    Boolean(own) || Boolean(augmentation) || Boolean(reranker?.needsModel);

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    if (!body) return;
    running.current?.abort();
    const controller = new AbortController();
    running.current = controller;
    setRefused(null);
    ask.mutate(
      { body, signal: controller.signal },
      {
        onSuccess: (data) => setAnswer(data),
        onError: (error) => {
          if (isAbortError(error)) return;
          const failure = toApiError(error);
          setRefused(failure);
          toast.error(
            new ApiError({
              status: failure.status,
              code: failure.code,
              requestId: failure.requestId,
              message: `Query failed: ${failure.message}`,
            }),
          );
        },
      },
    );
  };

  const onKey = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== "Enter" || event.shiftKey) return;
    if (event.nativeEvent.isComposing) return;
    event.preventDefault();
    // A held key would ask over and over.
    if (!event.repeat) submit();
  };

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <form
        noValidate
        onSubmit={submit}
        className="flex min-w-0 flex-col gap-3"
      >
        <Field
          label="Question"
          hint="Enter asks. Shift+Enter starts a new line."
          error={errors.query}
        >
          <Textarea
            rows={2}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={onKey}
          />
        </Field>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Field label="Strategy">
            <Select value={method} onChange={(e) => setMethod(e.target.value)}>
              {options(strategies)}
            </Select>
          </Field>
          <Field
            label="Query rewrite"
            hint={
              own
                ? "This strategy is a rewrite itself; no other can be added."
                : (rewriteReason ?? undefined)
            }
          >
            <Select
              value={own ? "" : augmentation}
              disabled={Boolean(own) || rewriteReason !== null}
              onChange={(e) =>
                setAugmentation(e.target.value as Augmentation | "")
              }
            >
              <option value="">None</option>
              {options(rewrites)}
            </Select>
          </Field>
          <Field
            label="Reranker"
            hint={
              reranker && !reranker.reorders
                ? `Picks from the best ${RERANK_CANDIDATES} chunks.`
                : undefined
            }
          >
            <Select value={rerank} onChange={(e) => setRerank(e.target.value)}>
              <option value="">None</option>
              {options(rerankers)}
            </Select>
          </Field>
          <Field
            label={`Results to return (1 to ${MAX_TOP_K})`}
            error={errors.topK}
          >
            <Input
              type="number"
              inputMode="numeric"
              min={1}
              max={MAX_TOP_K}
              value={topK}
              onChange={(e) => setTopK(e.target.value)}
            />
          </Field>
          {method === "hybrid" ? (
            <Field
              label="Vector weight (alpha)"
              hint="1 is by meaning only, 0 by words only."
              error={errors.alpha}
            >
              <Input
                type="number"
                inputMode="decimal"
                min={0}
                max={1}
                step={0.1}
                value={alpha}
                onChange={(e) => setAlpha(e.target.value)}
              />
            </Field>
          ) : null}
          {method === "mmr" ? (
            <Field
              label="Relevance weight (lambda)"
              hint="1 is relevance only, lower is more varied."
              error={errors.mmrLambda}
            >
              <Input
                type="number"
                inputMode="decimal"
                min={0}
                max={1}
                step={0.1}
                value={mmrLambda}
                onChange={(e) => setMmrLambda(e.target.value)}
              />
            </Field>
          ) : null}
        </div>
        {methods.isError && !methods.data ? (
          <p className="text-13 text-muted">
            The list of rerankers is not available.{" "}
            <button
              type="button"
              className="link cursor-pointer"
              onClick={() => void methods.refetch()}
            >
              Retry
            </button>
          </p>
        ) : null}
        {usesModel && vocabulary.llm?.configured === false ? (
          <p className="flex flex-wrap items-center gap-2 text-13 text-muted">
            No model is configured. A stub answers its part.
            <ProviderBadge provider="fake" />
          </p>
        ) : null}
        {files.length > 0 || chosen.size > 0 ? (
          <FileFilter files={files} chosen={chosen} onChange={setChosen} />
        ) : null}
        <div className="flex flex-wrap items-center gap-3">
          {/* Not `loading`: asking again stops the question that is on its way. */}
          <Button type="submit" variant="primary" disabled={!body}>
            Ask
          </Button>
          <p role="status" className="text-13 text-muted">
            {ask.isPending ? "Asking" : blocked}
          </p>
        </div>
      </form>
      {refused ? <Refusal error={refused} /> : null}
      {answer ? <QueryResults answer={answer} /> : null}
    </div>
  );
}

/** Asks the project's chunks a question. Reading stays possible when the project is archived. */
export function QueryPanel({ project }: { project: ProjectDetail }) {
  const vocabulary = $api.useQuery(
    "get",
    "/api/v1/vocabulary",
    {},
    { staleTime: Infinity },
  );
  return (
    <Card title="Ask the documents">
      {vocabulary.data ? (
        <QueryBox project={project} vocabulary={vocabulary.data} />
      ) : vocabulary.isError ? (
        <ErrorState
          error={vocabulary.error}
          onRetry={() => void vocabulary.refetch()}
        />
      ) : (
        <LoadingState label="Loading query settings" />
      )}
    </Card>
  );
}
