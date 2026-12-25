"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useLayoutEffect, useRef, useState } from "react";

import { AnalysisProgress } from "@/components/analysis/analysis-progress";
import { AnalysisReport } from "@/components/analysis/analysis-report";
import { CorpusResult } from "@/components/analysis/corpus-result";
import { useRefreshProjects } from "@/components/projects/use-project-actions";
import { Refusal } from "@/components/project/refusal";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Field, Select } from "@/components/ui/field";
import { Table, Td, Th } from "@/components/ui/table";
import { toast } from "@/components/ui/toast";
import { UploadStatus } from "@/components/upload/upload-status";
import { UploadZone } from "@/components/upload/upload-zone";
import { toApiError, type ApiError } from "@/lib/api/errors";
import type { CorpusAnalysis, IngestIssue } from "@/lib/api/types";
import { BUILDER_READY } from "@/lib/features";
import { graphFromChoices } from "@/lib/pipeline-graph";
import { retryHelps } from "@/lib/refusal";
import { saveAsProject, type SaveOutcome } from "@/lib/save-as-project";
import { redirectIfSignedOut } from "@/lib/session";
import type { UploadSelection } from "@/lib/upload-selection";
import {
  DEFAULT_OPTIONS,
  singleFile,
  useAnalyze,
  useContinueToVisualizer,
  type AnalysisOptions,
  type AnalysisPhase,
  type Budget,
  type Priority,
} from "@/lib/use-analysis";
import { pipelineName, useCreatePipeline } from "@/lib/use-create-pipeline";

const PRIORITIES: [Priority, string][] = [
  ["accuracy", "Accuracy"],
  ["speed", "Speed"],
  ["cost", "Cost"],
];
const BUDGETS: [Budget, string][] = [
  ["free", "Free"],
  ["low", "Low"],
  ["moderate", "Moderate"],
  ["high", "High"],
  ["unlimited", "Unlimited"],
];
/** Rows of files or problems listed; the rest are counted. */
const ROWS_SHOWN = 50;

function namesOf(selection: UploadSelection): string[] {
  return selection.kind === "batch"
    ? selection.files.map(({ path }) => path)
    : [selection.file.name];
}

const whatOf = (names: string[]) =>
  names.length === 1 ? names[0] : `${names.length} files`;

/**
 * The state of each file sent. There is one request, so they move together; per-file outcomes
 * arrive with its answer.
 */
function SentFiles({
  names,
  phase,
  percent,
}: {
  names: string[];
  phase: AnalysisPhase;
  percent: number;
}) {
  const state =
    phase === "failed"
      ? "Error"
      : phase === "cancelled"
        ? "Cancelled"
        : percent === 0
          ? "Pending"
          : percent < 100
            ? "Uploading"
            : "Analysing";
  return (
    <>
      <Table aria-label="Files sent">
        <thead>
          <tr>
            <Th>File</Th>
            <Th>State</Th>
          </tr>
        </thead>
        <tbody>
          {names.slice(0, ROWS_SHOWN).map((name, index) => (
            <tr key={index}>
              <Td className="min-w-40 wrap-anywhere">{name}</Td>
              <Td className={phase === "failed" ? "text-danger" : undefined}>
                {state}
              </Td>
            </tr>
          ))}
        </tbody>
      </Table>
      {names.length > ROWS_SHOWN ? (
        <p className="text-xs text-muted">
          Showing the first {ROWS_SHOWN} of {names.length} files.
        </p>
      ) : null}
    </>
  );
}

function Issues({ issues }: { issues: IngestIssue[] }) {
  if (issues.length === 0) return null;
  return (
    <>
      <ul aria-label="Files not saved" className="list-disc pl-5 wrap-anywhere">
        {issues.slice(0, ROWS_SHOWN).map((issue, index) => (
          <li key={index}>
            {issue.filename ? `${issue.filename}: ` : ""}
            {issue.message}
          </li>
        ))}
      </ul>
      {issues.length > ROWS_SHOWN ? (
        <p>And {issues.length - ROWS_SHOWN} more.</p>
      ) : null}
    </>
  );
}

const files = (n: number) => `${n} ${n === 1 ? "file" : "files"}`;

/** How a save ended, when the page did not move on to the project. */
function Saved({ outcome }: { outcome: SaveOutcome }) {
  const clean = outcome.kind === "saved" && outcome.failed.length === 0;
  const link =
    outcome.kind === "removed" ? null : (
      <Link
        className="link wrap-anywhere"
        href={`/projects/${outcome.projectId}`}
      >
        Open the project {outcome.name}
      </Link>
    );
  return (
    <div
      role={clean ? "status" : "alert"}
      className={
        clean
          ? "flex min-w-0 flex-col items-start gap-2 rounded-md border border-border p-3"
          : "flex min-w-0 flex-col items-start gap-2 rounded-md border border-danger bg-danger-soft p-3"
      }
    >
      {outcome.kind === "saved" ? (
        <p className="font-medium">
          {clean
            ? `${files(outcome.stored)} saved to a project.`
            : `Saved with problems: ${files(outcome.stored)} saved, ${files(outcome.failed.length)} not saved.`}
        </p>
      ) : (
        <>
          <p className="font-medium wrap-anywhere">
            {outcome.error === null && outcome.failed.length === 0
              ? "The upload was cancelled."
              : "No file could be saved."}{" "}
            {outcome.kind === "removed"
              ? "The new project was removed again, so nothing was saved."
              : "The new project is empty and could not be removed."}
          </p>
          {outcome.error ? (
            <p className="wrap-anywhere">{outcome.error.message}</p>
          ) : null}
          {outcome.kind === "kept" ? (
            <p className="wrap-anywhere">{outcome.removeError.message}</p>
          ) : null}
        </>
      )}
      <Issues issues={outcome.failed} />
      {link}
    </div>
  );
}

interface SaveState {
  /** The analysis run it belongs to. */
  run: number;
  busy: "save" | "build" | null;
  percent: number;
  outcome: SaveOutcome | null;
  error: ApiError | null;
}

const NOT_SAVED: SaveState = {
  run: -1,
  busy: null,
  percent: 0,
  outcome: null,
  error: null,
};

const keepTab = (event: BeforeUnloadEvent) => event.preventDefault();

/** Save as project, and Build pipeline, which saves first. One project per analysis at most. */
function useSave(run: number, selection: UploadSelection | undefined) {
  const router = useRouter();
  const refresh = useRefreshProjects();
  const pipeline = useCreatePipeline();
  const [kept, setKept] = useState<SaveState>(NOT_SAVED);
  const state = kept.run === run ? kept : NOT_SAVED;
  const running = useRef(false);
  const controller = useRef<AbortController | null>(null);
  // A save goes on when the page is left (cutting it could leave an empty project), but then
  // nothing is opened.
  const shown = useRef(false);
  useLayoutEffect(() => {
    shown.current = true;
    return () => {
      shown.current = false;
    };
  }, []);

  const build = (result: CorpusAnalysis, projectId: string, name: string) => {
    if (!result.choices) return;
    pipeline.create({
      name: pipelineName(name),
      projectId,
      graph: graphFromChoices(result.choices, {
        kind: "recommendation",
        ref: projectId,
      }),
    });
  };

  const start = async (result: CorpusAnalysis, then: "save" | "build") => {
    if (running.current || !selection) return;
    const earlier = state.outcome;
    // Saved already (with some files missing): build on that project.
    if (earlier && earlier.kind !== "removed") {
      if (then === "build") build(result, earlier.projectId, earlier.name);
      return;
    }
    running.current = true;
    controller.current = new AbortController();
    setKept({ ...NOT_SAVED, run, busy: then });
    window.addEventListener("beforeunload", keepTab);
    try {
      const outcome = await saveAsProject(selection, result, new Date(), {
        signal: controller.current.signal,
        onProgress: (percent) => setKept((now) => ({ ...now, percent })),
      });
      setKept({ ...NOT_SAVED, run, outcome });
      if (outcome.kind !== "saved") {
        if (outcome.error) redirectIfSignedOut(outcome.error);
        if (!shown.current) toast.error("The project could not be saved");
      } else {
        const skipped = outcome.skipped.length
          ? `; ${files(outcome.skipped.length)} skipped`
          : "";
        if (outcome.failed.length === 0) {
          toast.success(`Saved as the project ${outcome.name}${skipped}`);
          if (shown.current) {
            if (then === "build") {
              build(result, outcome.projectId, outcome.name);
            } else router.push(`/projects/${outcome.projectId}`);
          }
        } else if (!shown.current) {
          toast.error(
            `Saved as the project ${outcome.name}, but ${files(outcome.failed.length)} could not be saved`,
          );
        }
      }
    } catch (error) {
      const failure = toApiError(error);
      setKept({ ...NOT_SAVED, run, error: failure });
      if (!redirectIfSignedOut(failure) && !shown.current) {
        toast.error("The project could not be saved");
      }
    } finally {
      running.current = false;
      window.removeEventListener("beforeunload", keepTab);
      void refresh();
    }
  };

  return {
    ...state,
    /** The project this analysis was saved to, or that was left empty. */
    project:
      state.outcome && state.outcome.kind !== "removed" ? state.outcome : null,
    building: pipeline.isPending,
    start,
    cancel: () => controller.current?.abort(),
  };
}

export function AnalyzeView() {
  const analysis = useAnalyze("Analysis failed");
  const next = useContinueToVisualizer();
  const [options, setOptions] = useState<AnalysisOptions>(DEFAULT_OPTIONS);
  const { phase, asked, answer } = analysis;
  const save = useSave(analysis.run, asked?.selection);
  // Takes the focus when the button that was pressed goes away with the zone's selection.
  const region = useRef<HTMLDivElement>(null);
  // Where the focus goes when what was shown is dismissed: "Choose files".
  const files = useRef<HTMLDivElement>(null);
  const toFiles = () => files.current?.querySelector("button")?.focus();

  const running = phase === "running";
  const saving = save.busy !== null;
  const names = asked ? namesOf(asked.selection) : [];
  const single = asked ? singleFile(asked.selection) : null;
  const report = answer?.kind === "file" ? answer.analysis : null;
  const corpus = answer?.kind === "corpus" ? answer.result : null;
  // An empty project is not built on.
  const empty = save.outcome?.kind === "kept";

  const submit = (selection: UploadSelection) => {
    if (running || saving) return;
    next.reset();
    analysis.analyze(selection, options);
    region.current?.focus();
  };
  const dismiss = () => {
    next.reset();
    analysis.dismiss();
    toFiles();
  };

  return (
    <div className="flex min-w-0 flex-col gap-6 pb-8">
      <div ref={files} className="min-w-0">
        <Card title="Files">
          <div className="flex min-w-0 flex-col gap-4">
            <div className="flex flex-wrap gap-4">
              <Field label="Priority">
                <Select
                  value={options.priority}
                  disabled={running}
                  onChange={(event) =>
                    setOptions({
                      ...options,
                      priority: event.target.value as Priority,
                    })
                  }
                >
                  {PRIORITIES.map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Budget">
                <Select
                  value={options.budget}
                  disabled={running}
                  onChange={(event) =>
                    setOptions({
                      ...options,
                      budget: event.target.value as Budget,
                    })
                  }
                >
                  {BUDGETS.map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </Select>
              </Field>
            </div>
            <UploadZone
              submitLabel="Analyse"
              disabled={running || saving}
              onSubmit={submit}
            />
          </div>
        </Card>
      </div>

      <div
        ref={region}
        tabIndex={-1}
        className="flex min-w-0 flex-col gap-3 rounded-md empty:-mt-6"
      >
        {asked && running ? (
          <>
            <AnalysisProgress
              what={whatOf(names)}
              percent={analysis.percent}
              startedAt={asked.startedAt}
              onCancel={() => {
                analysis.cancel();
                region.current?.focus();
              }}
            />
            <SentFiles names={names} phase={phase} percent={analysis.percent} />
          </>
        ) : null}
        {asked && (phase === "failed" || phase === "cancelled") ? (
          <>
            {analysis.error ? (
              <Refusal error={analysis.error} />
            ) : (
              <p role="status">The analysis was cancelled.</p>
            )}
            <div className="flex flex-wrap gap-2">
              {!analysis.error || retryHelps(analysis.error) ? (
                <Button
                  onClick={() => {
                    analysis.again();
                    region.current?.focus();
                  }}
                >
                  Analyse again
                </Button>
              ) : null}
              <Button variant="ghost" onClick={dismiss}>
                Dismiss
              </Button>
            </div>
            <SentFiles names={names} phase={phase} percent={analysis.percent} />
          </>
        ) : null}
        {corpus ? (
          <CorpusResult
            result={corpus}
            busy={save.busy ?? (save.building ? "build" : null)}
            onDismiss={dismiss}
            onSave={
              corpus.analyzed_count > 0 && !save.project
                ? () => void save.start(corpus, "save")
                : undefined
            }
            onBuild={
              BUILDER_READY &&
              corpus.choices &&
              corpus.analyzed_count > 0 &&
              !empty
                ? () => void save.start(corpus, "build")
                : undefined
            }
          >
            {saving ? (
              <UploadStatus
                state={{
                  phase: "uploading",
                  percent: save.percent,
                  files: names.length,
                }}
                onCancel={save.cancel}
                onRetry={() => {}}
                onDismiss={() => {}}
              />
            ) : null}
            {save.error ? (
              <div className="flex flex-col gap-1">
                <p className="font-medium">
                  The project could not be created. Nothing was saved.
                </p>
                <Refusal error={save.error} />
              </div>
            ) : null}
            {save.outcome ? <Saved outcome={save.outcome} /> : null}
          </CorpusResult>
        ) : null}
      </div>

      {report && single ? (
        <AnalysisReport
          analysis={report}
          continuing={next.continuing}
          uploadError={next.error}
          onDismiss={dismiss}
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            toFiles();
          }}
          onContinue={() => {
            if (report.choices) next.proceed(single, report.choices.chunking);
          }}
        />
      ) : null}
    </div>
  );
}
