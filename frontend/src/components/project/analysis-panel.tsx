"use client";

import { useState } from "react";

import { Facts, spaced, when } from "@/components/project/facts";
import { Refusal } from "@/components/project/refusal";
import { LookupFailed } from "@/components/project/lookup-failed";
import { useProjectJob } from "@/components/project/use-project-job";
import { JobProgress } from "@/components/job-progress";
import { ProviderBadge } from "@/components/provider-badge";
import { ErrorState, LoadingState } from "@/components/states";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Field, Select } from "@/components/ui/field";
import { toast } from "@/components/ui/toast";
import { $api, toApiError } from "@/lib/api/client";
import type { ApiError } from "@/lib/api/errors";
import { useRefreshProjects } from "@/components/projects/use-project-actions";
import type { ProjectDetail, Vocabulary } from "@/lib/api/types";
import type { FinishedJob } from "@/lib/sse";

const RULES_JOB = ["project.analyze"];
const AI_JOB = ["project.ai_analyze"];
const AI_FAILED = "AI Analysis Failed";
/** File problems listed; the rest are counted. */
const PROBLEM_ROWS = 20;

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

interface Problem {
  filename: string;
  error: string;
}

/** The files of a result that have an error. */
function problemsIn(rows: unknown): Problem[] {
  return (Array.isArray(rows) ? rows : []).flatMap((row) =>
    isObject(row) && typeof row.error === "string" && row.error
      ? [{ filename: String(row.filename ?? ""), error: row.error }]
      : [],
  );
}

function Problems({ items }: { items: Problem[] }) {
  if (items.length === 0) return null;
  return (
    <>
      <ul className="list-disc pl-5">
        {items.slice(0, PROBLEM_ROWS).map((item, index) => (
          <li key={index} className="wrap-anywhere">
            {item.filename}: {item.error}
          </li>
        ))}
      </ul>
      {items.length > PROBLEM_ROWS ? (
        <p className="text-muted">
          And {items.length - PROBLEM_ROWS} more files with problems.
        </p>
      ) : null}
    </>
  );
}

/** How a run ended: the inline answer, or a finished job. */
function Outcome({
  kind,
  job,
  result,
  earlier,
  onDismiss,
}: {
  kind: "Analysis" | "AI analysis";
  job: FinishedJob | null;
  result: unknown;
  /** An earlier result is stored and stays on screen. */
  earlier: boolean;
  onDismiss: () => void;
}) {
  const data = isObject(result) ? result : null;
  const status = typeof data?.status === "string" ? data.status : null;
  const failed = job?.status === "failed" || status === "failed";
  const cancelled = job?.status === "cancelled";
  const problems = problemsIn(data?.files ?? data?.skipped_documents);
  const counted =
    typeof data?.analyzed_count === "number" &&
    typeof data.file_count === "number";
  const title = cancelled
    ? `${kind} was cancelled`
    : failed
      ? `${kind} failed`
      : status === "partial" || problems.length > 0
        ? `${kind} finished with problems`
        : `${kind} finished`;
  return (
    <div
      role={failed ? "alert" : "status"}
      className="flex min-w-0 flex-col gap-1"
    >
      <p className="flex flex-wrap items-center gap-2 font-medium">
        {title}
        <StatusBadge status={status ?? job?.status ?? "failed"} />
      </p>
      {job?.error ? (
        <p className="wrap-anywhere text-danger">{job.error}</p>
      ) : null}
      {typeof data?.error === "string" ? (
        <p className="wrap-anywhere text-danger">{data.error}</p>
      ) : null}
      {counted ? (
        <p>
          {String(data.analyzed_count)} of {String(data.file_count)} files
          analysed.
        </p>
      ) : null}
      <Problems items={problems} />
      {failed && earlier ? (
        <p className="text-muted">The earlier result is still shown.</p>
      ) : null}
      <Button
        size="sm"
        variant="ghost"
        className="self-start"
        onClick={onDismiss}
      >
        Dismiss
      </Button>
    </div>
  );
}

function Controls({
  project,
  vocabulary,
}: {
  project: ProjectDetail;
  vocabulary: Vocabulary;
}) {
  const refresh = useRefreshProjects();
  const rules = useProjectJob(project.id, RULES_JOB);
  const ai = useProjectJob(project.id, AI_JOB);
  const analyze = $api.useMutation(
    "post",
    "/api/v1/projects/{project_id}/analyze",
    { meta: { silent: true } },
  );
  const aiAnalyze = $api.useMutation(
    "post",
    "/api/v1/projects/{project_id}/ai-analyze",
    { meta: { silent: true } },
  );
  const [typed, setTyped] = useState<{
    priority?: string;
    budget?: string;
    model?: string;
  }>({});
  const [refused, setRefused] = useState<ApiError | null>(null);
  // The answer of an inline analysis (200).
  const [inline, setInline] = useState<unknown>(null);

  const stored = project.analysis_result?.recommendation;
  const last = stored?.status === "ok" ? stored : null;
  const priority = typed.priority ?? last?.priority ?? "accuracy";
  const budget = typed.budget ?? last?.budget ?? "moderate";
  const configured = vocabulary.llm?.configured === true;
  const model = typed.model ?? vocabulary.llm?.default_model ?? "";

  const archived = project.status === "archived";
  const blocked = archived
    ? "This project is archived. Unarchive it to run an analysis."
    : project.total_files === 0
      ? "Upload files before running an analysis."
      : project.unprocessed_files > 0
        ? "An analysis can start once the files are processed."
        : null;
  const sending = analyze.isPending || aiAnalyze.isPending;
  const unknown = rules.unknown || ai.unknown;
  const busy = Boolean(rules.job || ai.job) || unknown || sending;

  const clear = () => {
    setRefused(null);
    setInline(null);
    rules.dismiss();
    ai.dismiss();
  };

  const params = { path: { project_id: project.id } };

  const runRules = async () => {
    if (blocked || busy) return;
    clear();
    try {
      const answer = await analyze.mutateAsync({
        params: {
          ...params,
          query: { priority: priority as never, budget: budget as never },
        },
      });
      if ("job_id" in answer) rules.attach(answer.job_id);
      else {
        setInline(answer);
        await refresh();
      }
    } catch (error) {
      const failure = toApiError(error);
      const running = failure.details.id;
      // Already running (another tab): follow that job instead.
      if (failure.status === 409 && typeof running === "string") {
        rules.attach(running, failure.message);
      } else {
        setRefused(failure);
      }
    }
  };

  const runAi = async () => {
    if (blocked || busy) return;
    clear();
    try {
      const accepted = await aiAnalyze.mutateAsync({
        params,
        body: {
          model: configured && model ? model : null,
          priority: priority as never,
          budget: budget as never,
        },
      });
      ai.attach(accepted.job_id);
    } catch (error) {
      const failure = toApiError(error);
      const running = failure.details.id;
      // Already running (another tab): follow that job instead.
      if (failure.status === 409 && typeof running === "string") {
        ai.attach(running, failure.message);
      } else {
        setRefused(failure);
        toast.error(AI_FAILED);
      }
    }
  };

  const done =
    (run: typeof rules, kind: "rules" | "ai") => (job: FinishedJob) => {
      run.finish(job);
      if (kind === "ai" && job.status === "failed") toast.error(AI_FAILED);
      void refresh();
    };

  const analysis = project.analysis_result;
  const covered = analysis?.analyzed_at
    ? analysis.analyzed_count + analysis.failed_count
    : null;

  return (
    <div className="flex min-w-0 flex-col gap-3">
      {analysis && covered !== null ? (
        <div className="flex min-w-0 flex-col gap-1">
          <Facts
            items={[
              ["Last analysis", when(analysis.analyzed_at)],
              ["Files analysed", `${analysis.analyzed_count} of ${covered}`],
              ["Document type", spaced(analysis.document_type)],
            ]}
          />
          {project.analysis_documents_changed === true ? (
            <p className="text-warn">
              The documents changed since this analysis. Analyse again to
              include the change.
            </p>
          ) : project.analysis_documents_changed === null ? (
            <p className="text-warn">
              It is not known whether the documents changed since this
              analysis. Analyse again to be sure.
            </p>
          ) : null}
        </div>
      ) : null}

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <Field label="Priority">
          <Select
            value={priority}
            onChange={(e) => setTyped({ ...typed, priority: e.target.value })}
          >
            {(vocabulary.enums.priorities ?? []).map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Budget">
          <Select
            value={budget}
            onChange={(e) => setTyped({ ...typed, budget: e.target.value })}
          >
            {(vocabulary.enums.budgets ?? []).map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </Select>
        </Field>
        {configured ? (
          <Field label="Model for the AI analysis">
            <Select
              value={model}
              onChange={(e) => setTyped({ ...typed, model: e.target.value })}
            >
              {(vocabulary.llm?.models ?? []).map((value) => (
                <option key={value} value={value}>
                  {value}
                </option>
              ))}
            </Select>
          </Field>
        ) : null}
      </div>
      {configured ? null : (
        <p className="flex flex-wrap items-center gap-2 text-muted">
          No model is configured. A stub will answer, and the rules will fill
          in.
          <ProviderBadge provider="fake" />
        </p>
      )}

      <div className="flex flex-wrap items-center gap-3">
        <Button
          variant="primary"
          disabled={Boolean(blocked) || busy}
          onClick={() => void runRules()}
        >
          {analysis ? "Analyse again" : "Analyse"}
        </Button>
        <Button
          disabled={Boolean(blocked) || busy}
          onClick={() => void runAi()}
        >
          {project.content_profile
            ? "Run AI analysis again"
            : "Run AI analysis"}
        </Button>
        <p role="status" className="text-muted">
          {analyze.isPending ? "Analysing" : blocked}
        </p>
      </div>
      {unknown ? (
        <LookupFailed
          onRetry={() => {
            rules.lookAgain();
            ai.lookAgain();
          }}
        />
      ) : null}
      {project.content_profile ? null : (
        <p className="text-muted">
          {project.analysis_outdated && project.analysis_result
            ? "The stored AI analysis was made by an older version and cannot be shown. Run it again."
            : "No AI analysis yet."}
        </p>
      )}

      {refused ? <Refusal error={refused} /> : null}

      {rules.job ? (
        <JobProgress
          key={rules.job.id}
          jobId={rules.job.id}
          label="Analysis"
          onDone={done(rules, "rules")}
        />
      ) : null}
      {ai.job ? (
        <>
          {ai.job.note ? (
            <p className="wrap-anywhere text-muted">{ai.job.note}</p>
          ) : null}
          <JobProgress
            key={ai.job.id}
            jobId={ai.job.id}
            label="AI analysis"
            onDone={done(ai, "ai")}
          />
        </>
      ) : null}
      {inline ? (
        <Outcome
          kind="Analysis"
          job={null}
          result={inline}
          earlier={Boolean(analysis)}
          onDismiss={() => setInline(null)}
        />
      ) : null}
      {rules.finished ? (
        <Outcome
          kind="Analysis"
          job={rules.finished}
          result={rules.finished.result}
          earlier={Boolean(analysis)}
          onDismiss={rules.dismiss}
        />
      ) : null}
      {ai.finished ? (
        <Outcome
          kind="AI analysis"
          job={ai.finished}
          result={ai.finished.result}
          earlier={Boolean(project.content_profile)}
          onDismiss={ai.dismiss}
        />
      ) : null}
    </div>
  );
}

/** Starts the rule analysis and the AI analysis of the project's documents, and follows them. */
export function AnalysisPanel({ project }: { project: ProjectDetail }) {
  const vocabulary = $api.useQuery(
    "get",
    "/api/v1/vocabulary",
    {},
    { staleTime: Infinity },
  );
  return (
    <Card title="Analysis">
      <div className="text-13">
        {vocabulary.data ? (
          <Controls project={project} vocabulary={vocabulary.data} />
        ) : vocabulary.isError ? (
          <ErrorState
            error={vocabulary.error}
            onRetry={() => void vocabulary.refetch()}
          />
        ) : (
          <LoadingState label="Loading analysis settings" />
        )}
      </div>
    </Card>
  );
}
