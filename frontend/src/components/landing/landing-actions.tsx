"use client";

import { useRef } from "react";

import { AnalysisProgress } from "@/components/analysis/analysis-progress";
import { AnalysisReport } from "@/components/analysis/analysis-report";
import { Button, LinkButton } from "@/components/ui/button";
import { toast } from "@/components/ui/toast";
import { $api } from "@/lib/api/client";
import { isSignedOut } from "@/lib/session";
import { check } from "@/lib/upload-selection";
import {
  singleFile,
  useAnalyze,
  useContinueToVisualizer,
} from "@/lib/use-analysis";

const PICKED = [".pdf", ".txt", ".md"];

/** "Analyse a file" from the front page: one file, its report, and on to the visualizer. */
function QuickAnalysis() {
  const analysis = useAnalyze("Scan failed");
  const next = useContinueToVisualizer();
  const input = useRef<HTMLInputElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const vocabulary = $api.useQuery(
    "get",
    "/api/v1/vocabulary",
    {},
    { staleTime: Infinity },
  ).data;

  const { phase, asked, answer } = analysis;
  const running = phase === "running";
  const file = asked ? singleFile(asked.selection) : null;
  const report = answer?.kind === "file" ? answer.analysis : null;

  return (
    <>
      <Button
        ref={button}
        variant="primary"
        loading={running}
        onClick={() => input.current?.click()}
      >
        Analyse a file
      </Button>
      <input
        ref={input}
        type="file"
        className="sr-only"
        tabIndex={-1}
        aria-label="File to analyse"
        accept={PICKED.join(",")}
        onChange={(event) => {
          const picked = event.target.files?.[0];
          // So that picking the same file again is a change too.
          event.target.value = "";
          if (!picked || running) return;
          // Only what is certain to be refused; the server decides about the rest.
          const verdict = check(
            picked,
            vocabulary?.limits,
            vocabulary?.file_types,
          );
          if (verdict.level === "error") {
            toast.error(`Scan failed: ${verdict.message}`);
            return;
          }
          next.reset();
          analysis.analyze({ kind: "file", file: picked });
        }}
      />
      <LinkButton href="/dashboard">Open dashboard</LinkButton>
      {running && asked && file ? (
        <div className="w-full">
          <AnalysisProgress
            what={file.name}
            percent={analysis.percent}
            startedAt={asked.startedAt}
            onCancel={() => {
              analysis.dismiss();
              button.current?.focus();
            }}
          />
        </div>
      ) : null}
      {report && file ? (
        <AnalysisReport
          analysis={report}
          continuing={next.continuing}
          onDismiss={() => {
            next.reset();
            analysis.dismiss();
          }}
          onContinue={() => {
            if (report.choices) next.proceed(file, report.choices.chunking);
          }}
        />
      ) : null}
    </>
  );
}

/**
 * The front page's actions for who is looking. While that is not known neither set is shown, and
 * the line keeps its height.
 */
export function LandingActions() {
  // A 401 here only means "not signed in": no redirect.
  const me = $api.useQuery(
    "get",
    "/api/v1/auth/me",
    {},
    { meta: { anonymous: true } },
  );
  const user = isSignedOut(me.error) ? undefined : me.data;
  return (
    <div className="flex min-h-8 flex-wrap items-start gap-2">
      {user ? (
        <QuickAnalysis />
      ) : me.isPending ? null : (
        <>
          <LinkButton variant="primary" href="/login">
            Sign in
          </LinkButton>
          <LinkButton href="/benchmarks">See the benchmark</LinkButton>
        </>
      )}
    </div>
  );
}
