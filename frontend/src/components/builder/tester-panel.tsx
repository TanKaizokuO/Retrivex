"use client";

import { ChevronDown, ChevronRight } from "lucide-react";
import { useId, useRef, useState } from "react";
import { useStore } from "zustand";
import { useShallow } from "zustand/react/shallow";

import { useBuilder } from "@/components/builder/context";
import { nodeTitles, pair } from "@/components/builder/node-info";
import { RetrievalCheck } from "@/components/builder/retrieval-check";
import { labelOf } from "@/components/project/facts";
import { TraceTable } from "@/components/project/trace-table";
import { ProviderBadge } from "@/components/provider-badge";
import { ErrorState, LoadingState } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Field, Input, Select } from "@/components/ui/field";
import { $api, api } from "@/lib/api/client";
import type { PipelineTest } from "@/lib/api/types";
import { formatUsd } from "@/lib/format";
import { scoreInsight, testConfigFrom } from "@/lib/test-config";
import { useLatestRequest } from "@/lib/use-latest-request";

const VERDICTS = { good: "ok", acceptable: "info", poor: "warn" } as const;

/** The stub's text must never pass for a real model's. */
function Model({ provider }: { provider: string }) {
  return provider === "fake" ? (
    <Badge tone="warn">Offline stub model</Badge>
  ) : (
    <ProviderBadge provider={provider} />
  );
}

function Judge({ judge }: { judge: PipelineTest["judge"] }) {
  return (
    <section aria-label="Judge" className="flex min-w-0 flex-col gap-1">
      <h3 className="flex flex-wrap items-center gap-2 text-13 font-semibold">
        {judge.status === "ok" ? "Judge" : null}
        {judge.status === "judge_failed" && "Judge failed"}
        {judge.status === "skipped" && "Not judged"}
        {judge.status === "ok" && judge.verdict && (
          <Badge tone={VERDICTS[judge.verdict]}>{judge.verdict}</Badge>
        )}
        {judge.provider && <Model provider={judge.provider} />}
      </h3>
      {judge.status === "ok" ? (
        <p className="text-13">
          Relevance {judge.relevance ?? "Not available"} of 5, faithfulness{" "}
          {judge.faithfulness ?? "Not available"} of 5, completeness{" "}
          {judge.completeness ?? "Not available"} of 5
        </p>
      ) : (
        <p dir="auto" className="text-13 wrap-anywhere text-warn">
          {judge.error ?? "The server gave no reason."}
        </p>
      )}
    </section>
  );
}

function Result({ answer }: { answer: PipelineTest }) {
  const { retrieval, rerank, context_chunk_ids, index } = answer;
  const found = new Map(
    [...retrieval.results, ...(rerank?.results ?? [])].map((r) => [
      r.chunk_id,
      r,
    ]),
  );
  const cited = new Map(answer.answer.citations.map((c) => [c.index, c]));
  const scores = retrieval.results.map((r) => r.score);
  // `score` is scaled so that the best is 1, and multi-query adds up ranks: only the vector
  // similarity of a plain semantic search says how close the passages are.
  const summed =
    retrieval.augmentation?.kind === "multi_query" &&
    retrieval.augmentation.status === "ok";
  const cosines = summed
    ? []
    : retrieval.results.flatMap((r) => r.scores.vector ?? []);
  const insight = scoreInsight(cosines, retrieval.method, rerank !== null);

  return (
    <div className="flex min-w-0 flex-col gap-3">
      <p dir="auto" className="text-13 font-medium wrap-anywhere">
        {answer.query}
      </p>
      {answer.status === "partial" && (
        <div className="text-13 text-warn">
          <Badge tone="warn">Partial</Badge>
          <ul aria-label="Notes of the test">
            {answer.notes.map((note, at) => (
              <li key={at} dir="auto" className="wrap-anywhere">
                {note}
              </li>
            ))}
          </ul>
        </div>
      )}
      {index.embedded_chunks === 0 && (
        <p role="status" className="text-13 text-warn">
          Nothing to search: no chunk of this project is embedded with this
          model. Run the pipeline first.
        </p>
      )}
      <section aria-label="Answer" className="flex min-w-0 flex-col gap-1">
        <h3 className="flex flex-wrap items-center gap-2 text-13 font-semibold">
          Answer
          {answer.answer.provider && (
            <Model provider={answer.answer.provider} />
          )}
        </h3>
        {answer.answer.status === "ok" ? (
          <p
            dir="auto"
            tabIndex={0}
            className="max-h-64 overflow-y-auto text-13 whitespace-pre-wrap wrap-anywhere"
          >
            {answer.answer.text}
          </p>
        ) : (
          <p dir="auto" className="text-13 wrap-anywhere text-danger">
            {answer.answer.status === "failed"
              ? "The answer failed: "
              : "No answer: "}
            {answer.answer.error ?? "the server gave no reason"}
          </p>
        )}
        {answer.answer.notes.map((note, at) => (
          <p key={at} dir="auto" className="text-13 wrap-anywhere text-warn">
            {note}
          </p>
        ))}
      </section>
      {context_chunk_ids.length > 0 && (
        <section aria-label="Passages given to the model">
          <h3 className="text-13 font-semibold">Passages given to the model</h3>
          <ol className="flex flex-col gap-1 text-13">
            {context_chunk_ids.map((id, at) => {
              const chunk = found.get(id);
              const citation = cited.get(at + 1);
              const name =
                chunk?.filename ?? citation?.filename ?? "Unknown file";
              const title = (
                <>
                  [{at + 1}] <span dir="auto">{name}</span>
                  {citation ? " (cited)" : ""}
                </>
              );
              return (
                <li key={id} className="min-w-0 wrap-anywhere">
                  {chunk ? (
                    <details>
                      <summary className="cursor-pointer">{title}</summary>
                      <p
                        dir="auto"
                        className="max-h-40 overflow-y-auto rounded-sm bg-sunken p-2 whitespace-pre-wrap"
                        tabIndex={0}
                      >
                        {chunk.text}
                      </p>
                    </details>
                  ) : (
                    title
                  )}
                </li>
              );
            })}
          </ol>
        </section>
      )}
      <Judge judge={answer.judge} />
      {scores.length > 0 && (
        <p className="text-13">
          {retrieval.results.length} passages found, scores{" "}
          {Math.min(...scores).toFixed(3)} to {Math.max(...scores).toFixed(3)}.
          {insight
            ? ` ${insight} Closest passage's cosine similarity: ${Math.max(...cosines).toFixed(3)}.`
            : ""}
        </p>
      )}
      <TraceTable trace={answer.trace} label="Stages of the test question" />
      <p className="text-13">
        Cost of this test: {formatUsd(answer.total_cost_usd)}
      </p>
    </div>
  );
}

function Samples({
  projectId,
  onAsk,
  disabled,
}: {
  projectId: string;
  onAsk: (query: string) => void;
  disabled: boolean;
}) {
  const samples = $api.useQuery(
    "get",
    "/api/v1/projects/{project_id}/sample-queries",
    { params: { path: { project_id: projectId } } },
  );
  if (!samples.data) {
    return samples.isError ? (
      <ErrorState
        error={samples.error}
        onRetry={() => void samples.refetch()}
      />
    ) : (
      <LoadingState label="Loading sample questions" />
    );
  }
  if (samples.data.queries.length === 0) return null;
  return (
    <ul aria-label="Sample questions" className="flex flex-wrap gap-2">
      {samples.data.queries.slice(0, 6).map(({ query }) => (
        <li key={query} className="max-w-full">
          <Button
            size="sm"
            className="h-auto max-w-full py-1 text-left"
            disabled={disabled}
            onClick={() => onAsk(query)}
          >
            {/* The button's own class keeps one line; the question's text may wrap. */}
            <span className="min-w-0 whitespace-normal wrap-anywhere">
              {query}
            </span>
          </Button>
        </li>
      ))}
    </ul>
  );
}

function Tester({ projectId }: { projectId: string }) {
  const { store, rules, vocabulary } = useBuilder();
  const [question, setQuestion] = useState("");
  const [picked, setPicked] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const request = useLatestRequest<{ answer: PipelineTest; path: string }>();
  const project = $api.useQuery("get", "/api/v1/projects/{project_id}", {
    params: { path: { project_id: projectId } },
  });
  const warnings = useStore(
    store,
    useShallow((s) =>
      (s.report?.warnings ?? []).map((w) => `${w.code}\n${w.message}`),
    ),
  ).map(pair);
  const replaces = warnings.some(([code]) => code === "replaces_project_chunks");
  const unprepared = warnings.find(
    ([code]) => code === "files_without_chunks",
  )?.[1];
  // Strings, so a canvas change that alters nothing sent renders nothing.
  const sent = useStore(
    store,
    useShallow((s) => {
      const graph = {
        nodes: s.nodes.map((n) => ({
          id: n.id,
          type: n.type as string,
          config: n.data.config ?? {},
        })),
        edges: s.edges,
      };
      const built = testConfigFrom(graph, {
        embeddingModel: vocabulary.defaults?.embedding_model as
          string | undefined,
        retriever: picked,
      });
      if (!built) return [] as string[];
      const titles = nodeTitles(s.nodes, rules);
      const method = (id: string) => {
        const node = graph.nodes.find((n) => n.id === id);
        const primary = node?.config.primary as string | undefined;
        return labelOf(vocabulary, "retrieval", primary ?? "hybrid");
      };
      const name = (id: string) => `${titles.get(id)} (${method(id)})`;
      const { retriever, reranker, generator } = built.path;
      const path = [
        name(retriever),
        ...[reranker, generator].flatMap((id) =>
          id ? [titles.get(id)] : [],
        ),
      ].join(", ");
      const retrievers = graph.nodes.filter((n) => n.type === "retriever");
      return [
        JSON.stringify(built.config),
        retriever,
        path,
        built.blocked ?? "",
        JSON.stringify(
          retrievers.length > 1
            ? retrievers.map((r) => [r.id, name(r.id)])
            : [],
        ),
        ...built.notes,
      ];
    }),
  );
  const [config, from, path, stopped, choices, ...notes] = sent;
  if (config === undefined) {
    return (
      <p className="text-13">
        Add a Retriever node to test questions against the project.
      </p>
    );
  }
  const unchunked = project.data?.total_chunks === 0;
  const busy = request.status === "pending";
  const blocked = busy || unchunked || !project.data || stopped !== "";
  const paths = JSON.parse(choices) as [string, string][];
  const prefix = `${from}\n${config}\n`;

  const ask = (text: string) => {
    const query = text.trim();
    if (!query || blocked) return;
    setQuestion(query);
    // A sample, "Run again" and "Retry" go away or are disabled while the answer is on its way.
    input.current?.focus();
    request.run(prefix + query, async (signal) => {
      const { data } = await api.POST(
        "/api/v1/projects/{project_id}/pipeline-test",
        {
          params: { path: { project_id: projectId } },
          body: { query, config: JSON.parse(config) },
          signal,
        },
      );
      return { answer: data!, path: paths.length > 0 ? path : "" };
    });
  };

  return (
    <div className="flex min-w-0 flex-col gap-3">
      {project.isError && !project.data && (
        <ErrorState
          error={project.error}
          onRetry={() => void project.refetch()}
        />
      )}
      {unchunked && (
        <p role="status" className="text-13 text-warn">
          Nothing to search: this project has no chunks yet. Run the pipeline
          first.
        </p>
      )}
      {stopped && (
        <p role="status" className="text-13 text-warn">
          {stopped}
        </p>
      )}
      {replaces && !unchunked && (
        <p role="status" className="text-13 text-warn">
          Run the pipeline first: these answers use the previous chunks.
        </p>
      )}
      {unprepared && !unchunked && (
        <p role="status" className="text-13 wrap-anywhere text-warn">
          {unprepared}.
        </p>
      )}
      {notes.map((note) => (
        <p key={note} className="text-xs text-muted">
          {note}
        </p>
      ))}
      {paths.length > 0 && (
        <Field label="Path to test">
          <Select value={from} onChange={(e) => setPicked(e.target.value)}>
            {paths.map(([id, name]) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </Select>
        </Field>
      )}
      <Samples projectId={projectId} onAsk={ask} disabled={blocked} />
      <form
        className="flex min-w-0 flex-wrap items-center gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          ask(question);
        }}
      >
        <Input
          ref={input}
          aria-label="Test question"
          className="min-w-0 flex-1 basis-48"
          value={question}
          maxLength={2000}
          placeholder="Ask about the project's documents"
          onChange={(event) => setQuestion(event.target.value)}
        />
        {/* Not `disabled` while asking: a disabled button would drop the focus. */}
        <Button
          type="submit"
          variant="primary"
          loading={busy}
          disabled={!busy && (blocked || !question.trim())}
        >
          Ask
        </Button>
      </form>
      {busy && (
        <p role="status" className="text-13 text-muted">
          Asking…
        </p>
      )}
      {request.status === "error" && (
        <ErrorState error={request.error} onRetry={() => ask(question)} />
      )}
      {request.status === "done" && (
        <>
          {!request.key.startsWith(prefix) && (
            <p role="status" className="text-13 text-warn">
              {request.key.startsWith(`${from}\n`)
                ? "The pipeline changed since this answer."
                : "This answer is from another path."}
            </p>
          )}
          {request.data.path && (
            <p
              data-testid="tested-path"
              dir="auto"
              className="text-13 wrap-anywhere text-muted"
            >
              Tested: {request.data.path}
            </p>
          )}
          <Result answer={request.data.answer} />
          <div className="flex flex-wrap gap-2">
            <Button size="sm" onClick={() => ask(request.data.answer.query)}>
              Run again
            </Button>
            <Button
              size="sm"
              onClick={() => {
                request.reset();
                setQuestion("");
                input.current?.focus();
              }}
            >
              Try a different query
            </Button>
          </div>
        </>
      )}
      <RetrievalCheck projectId={projectId} />
    </div>
  );
}

/** Below the canvas: ask the project a question with the canvas's settings. */
export function TesterPanel() {
  const { store } = useBuilder();
  const projectId = useStore(store, (s) => s.projectId);
  const [open, setOpen] = useState(false);
  const id = useId();
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <section
      aria-label="Question tester"
      className="min-w-0 border-t border-border"
    >
      <h2>
        <button
          type="button"
          aria-expanded={open}
          aria-controls={id}
          className="flex w-full cursor-pointer items-center gap-2 px-3 py-2 text-13 font-semibold"
          onClick={() => setOpen(!open)}
        >
          <Chevron aria-hidden className="size-4" />
          Test a question
        </button>
      </h2>
      {/* Unmounted when closed, which also drops a request under way. */}
      <div id={id} hidden={!open} className="max-h-[70dvh] overflow-y-auto">
        {open && (
          <div className="p-3 pt-0">
            {projectId === null ? (
              <p className="text-13">
                Choose a project on the Source node to ask questions.
              </p>
            ) : (
              <Tester key={projectId} projectId={projectId} />
            )}
          </div>
        )}
      </div>
    </section>
  );
}
