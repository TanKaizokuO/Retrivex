"use client";

import { CalibrationBlock } from "@/components/bench/calibration-table";
import {
  ContextualTable,
  ParityTable,
} from "@/components/bench/contextual-table";
import { HoldoutPanel } from "@/components/bench/holdout-panel";
import { SweepResults } from "@/components/bench/sweep-results";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { $api, toApiError } from "@/lib/api/client";
import type { BenchReport } from "@/lib/api/types";
import { calibrationSentence } from "@/lib/bench";

/** The sections of the committed report. */
export function Report({ report }: { report: BenchReport }) {
  const current = Math.max(
    0,
    ...report.calibrations.map((c) => c.rules_revision),
  );
  // The newest rules first; the order within a revision is the API's (real embedders first).
  const calibrations = [...report.calibrations].sort(
    (a, b) => b.rules_revision - a.rules_revision,
  );
  return (
    <div className="flex min-w-0 flex-col gap-10">
      {report.unreadable.length > 0 && (
        <p role="alert" className="rounded-md bg-warn-soft p-3 text-warn">
          Some committed results could not be read and are missing below:{" "}
          <span className="font-mono">{report.unreadable.join(", ")}</span>
        </p>
      )}
      <HoldoutPanel
        calibrations={report.holdout}
        comparison={report.holdout_comparison}
        unreadable={report.unreadable}
      />
      {calibrations.length > 0 && (
        <section
          aria-labelledby="calibration-title"
          className="flex flex-col gap-6"
        >
          <div className="flex flex-col gap-1">
            <h2 id="calibration-title" className="text-base font-semibold">
              Recommender calibration, in-sample
            </h2>
            <p className="max-w-prose text-muted">
              Regret is the best grid cell&apos;s MRR@10 minus that of the
              choice; lower is better. The rules and these results share one
              corpus.
            </p>
          </div>
          {calibrations.map((calibration) => (
            <CalibrationBlock
              key={calibration.source}
              calibration={calibration}
              sentence={calibrationSentence(
                calibration,
                report.holdout_comparison,
              )}
              earlier={calibration.rules_revision < current}
            />
          ))}
        </section>
      )}
      {report.sweeps.map((sweep) => (
        <section
          key={sweep.source}
          aria-labelledby={`sweep-${sweep.source}`}
          className="flex min-w-0 flex-col gap-4"
        >
          <h2 id={`sweep-${sweep.source}`} className="text-base font-semibold">
            Sweep &ldquo;{sweep.name}&rdquo;: {sweep.cells} configurations,{" "}
            {sweep.failed_cells} failed
          </h2>
          <SweepResults cells={sweep.configs} provenance={sweep} />
        </section>
      ))}
      {report.contextual.length > 0 && (
        <section
          aria-labelledby="contextual-title"
          className="flex flex-col gap-6"
        >
          <h2 id="contextual-title" className="text-base font-semibold">
            Contextual chunking against plain chunks
          </h2>
          {report.contextual.map((result) => (
            <ContextualTable key={result.source} result={result} />
          ))}
        </section>
      )}
      {report.parity.length > 0 && (
        <section aria-labelledby="parity-title" className="flex flex-col gap-6">
          <div className="flex flex-col gap-1">
            <h2 id="parity-title" className="text-base font-semibold">
              Search backends: memory and Postgres
            </h2>
            <p className="max-w-prose text-muted">
              Sweeps search in memory; the product searches Postgres. Keyword
              scoring differs between the two.
            </p>
          </div>
          {report.parity.map((result) => (
            <ParityTable key={result.source} result={result} />
          ))}
        </section>
      )}
    </div>
  );
}

export function CommittedResults() {
  const query = $api.useQuery(
    "get",
    "/api/v1/bench/report",
    {},
    { meta: { anonymous: true }, staleTime: 5 * 60_000 },
  );
  if (query.data) return <Report report={query.data} />;
  if (query.isError) {
    if (toApiError(query.error).status === 404) {
      return (
        <EmptyState title="No benchmark results have been committed yet" />
      );
    }
    return <ErrorState error={query.error} onRetry={() => query.refetch()} />;
  }
  return <LoadingState label="Loading committed results" />;
}
