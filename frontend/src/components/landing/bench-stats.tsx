"use client";

import Link from "next/link";
import type { ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { $api, toApiError } from "@/lib/api/client";
import type { BenchReport, BenchSummary } from "@/lib/api/types";
import { displayLabel, fixed3, MRR } from "@/lib/bench";
import {
  notShownHeldOut,
  provenance,
  quotedCalibration,
  regretSentence,
  runDate,
} from "@/lib/bench-copy";

function Tile({
  term,
  value,
  children,
}: {
  term: string;
  value: string;
  children?: ReactNode;
}) {
  return (
    <div className="min-w-0 rounded-md border border-border bg-surface p-4">
      <dt className="text-xs text-muted">{term}</dt>
      <dd className="font-mono text-xl font-semibold tabular-nums">{value}</dd>
      {children ? (
        <dd className="text-13 wrap-anywhere text-muted">{children}</dd>
      ) : null}
    </div>
  );
}

/** The measured figures and where they come from. A figure the API does not give is left out. */
export function BenchStats({
  summary,
  report,
}: {
  summary: BenchSummary;
  report?: BenchReport;
}) {
  const counts = summary.environment.golden_counts as
    { total?: unknown } | null | undefined;
  const questions = typeof counts?.total === "number" ? counts.total : null;
  const best = summary.best;
  const score = best?.metrics[MRR];
  const calibration = report ? quotedCalibration(report.calibrations) : null;
  const regret = calibration
    ? regretSentence(
        calibration.choices,
        {
          model: calibration.embedder,
          provider: calibration.embedding_provider,
        },
        notShownHeldOut(report?.holdout_comparison, calibration),
      )
    : null;
  const calibrated = calibration ? runDate(calibration.generated_at) : null;
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <dl className="grid gap-3 sm:grid-cols-3">
        <Tile term="Configurations tested" value={String(summary.cells)}>
          {summary.failed_cells > 0 ? `${summary.failed_cells} failed` : null}
        </Tile>
        {questions !== null ? (
          <Tile term="Golden questions" value={String(questions)} />
        ) : null}
        {best && typeof score === "number" && Number.isFinite(score) ? (
          <Tile term="Best MRR@10" value={fixed3(score)}>
            <span className="font-mono">{displayLabel(best.label)}</span>
            {best.stub_llm ? (
              <>
                {" "}
                <Badge tone="warn">Stub LLM</Badge>
              </>
            ) : null}
          </Tile>
        ) : null}
      </dl>
      <p className="max-w-prose text-13 text-muted">
        {provenance(summary.environment)}
      </p>
      {regret ? (
        <p className="max-w-prose">
          {regret}
          {calibrated ? (
            <span className="block text-13 text-muted">
              Recommender calibration, run on {calibrated}.
            </span>
          ) : null}
        </p>
      ) : null}
      <p>
        <Link className="link" href="/benchmarks">
          See all results
        </Link>
      </p>
    </div>
  );
}

/** "Measured results" with its loading, missing and failed states. Public: no sign-in. */
export function MeasuredResults() {
  const options = { meta: { anonymous: true } };
  const summary = $api.useQuery("get", "/api/v1/bench/summary", {}, options);
  // Only for the regret line; without it that line is left out.
  const report = $api.useQuery("get", "/api/v1/bench/report", {}, options);
  return (
    <section aria-labelledby="measured" className="flex min-w-0 flex-col gap-3">
      <h2 id="measured" className="text-base font-semibold">
        Measured results
      </h2>
      {summary.data ? (
        <BenchStats summary={summary.data} report={report.data} />
      ) : summary.isPending ? (
        <div role="status">
          <span className="sr-only">Loading the benchmark results</span>
          <Skeleton className="h-24 w-full" />
        </div>
      ) : toApiError(summary.error).status === 404 ? (
        <p className="text-muted">No benchmark has been committed yet.</p>
      ) : (
        <div role="alert" className="flex flex-col items-start gap-2">
          <p className="text-danger">
            The benchmark results could not be loaded.
          </p>
          <Button size="sm" onClick={() => void summary.refetch()}>
            Retry
          </Button>
        </div>
      )}
    </section>
  );
}
