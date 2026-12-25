"use client";

import Link from "next/link";
import { useState } from "react";

import { TraceTable } from "@/components/project/trace-table";
import { ProviderBadge } from "@/components/provider-badge";
import { StatusBadge } from "@/components/status-badge";
import type { EnrichedQuery, QueryResult } from "@/lib/api/types";
import { formatPercent } from "@/lib/format";
import { cn } from "@/lib/utils";

/** Characters of a chunk shown before it is opened. */
const PREVIEW = 600;

const plural = (count: number, one: string) =>
  `${count.toLocaleString("en-US")} ${one}${count === 1 ? "" : "s"}`;

const significant = new Intl.NumberFormat("en-US", {
  maximumSignificantDigits: 3,
});

/** Cosine similarity, the one score with a fixed meaning, so the one with bands. */
function Similarity({ value }: { value: number }) {
  const band =
    value >= 0.8
      ? { word: "High", text: "text-ok" }
      : value >= 0.5
        ? { word: "Medium", text: "text-warn" }
        : { word: "Low", text: "text-danger" };
  return (
    <span className={cn("font-medium", band.text)}>
      Similarity {formatPercent(value)} ({band.word})
    </span>
  );
}

/** The score the list is ordered by, with a bar relative to the best one shown. */
function RankingScore({ value, best }: { value: number; best: number }) {
  return (
    <span className="flex items-center gap-2">
      <span>
        <span className="text-muted">Ranking score </span>
        <span className="font-mono tabular-nums">
          {significant.format(value)}
        </span>
      </span>
      {best > 0 ? (
        <span
          aria-hidden
          className="h-1.5 w-16 overflow-hidden rounded-full bg-border"
        >
          <span
            className="block h-full bg-accent"
            style={{ width: `${Math.max(0, (value / best) * 100)}%` }}
          />
        </span>
      ) : null}
    </span>
  );
}

function ResultItem({
  result,
  best,
  unscored,
}: {
  result: QueryResult;
  best: number;
  /** A reranker ran but gave this chunk no score: its number is on another scale. */
  unscored: boolean;
}) {
  const [open, setOpen] = useState(false);
  const long = result.text.length > PREVIEW;
  const similarity = result.scores.vector;
  return (
    <li className="flex min-w-0 flex-col gap-1 rounded-md border border-border p-3">
      <p className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="font-mono text-muted">{result.rank}.</span>
        <Link
          href={`/visualizer?documentId=${result.document_id}`}
          className="link min-w-0 font-medium wrap-anywhere"
          prefetch={false}
        >
          {result.filename || "Unnamed file"}
        </Link>
        <span className="text-xs text-muted">
          characters {result.start_char.toLocaleString("en-US")} to{" "}
          {result.end_char.toLocaleString("en-US")}
        </span>
      </p>
      <p className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
        {typeof similarity === "number" ? (
          <Similarity value={similarity} />
        ) : null}
        {unscored ? (
          <span className="text-warn">Not scored by the reranker</span>
        ) : (
          <RankingScore value={result.score} best={best} />
        )}
      </p>
      <p className="min-w-0 wrap-anywhere whitespace-pre-wrap">
        {long && !open ? `${result.text.slice(0, PREVIEW)}…` : result.text}
      </p>
      {long ? (
        <button
          type="button"
          className="link min-h-6 cursor-pointer self-start text-xs"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          {open ? "Show less" : "Show the whole text"}
        </button>
      ) : null}
    </li>
  );
}

function Rewrites({
  augmentation,
}: {
  augmentation: NonNullable<EnrichedQuery["augmentation"]>;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <p className="flex flex-wrap items-center gap-2">
        <span className="font-medium">
          {augmentation.kind === "hyde"
            ? "Hypothetical answer searched with"
            : "Queries searched with"}
        </span>
        {augmentation.provider ? (
          <ProviderBadge provider={augmentation.provider} />
        ) : null}
        {augmentation.status === "failed" ? (
          <StatusBadge status="failed" />
        ) : null}
      </p>
      {augmentation.error ? (
        <p className="wrap-anywhere text-danger">{augmentation.error}</p>
      ) : null}
      <ul className="list-disc pl-5 text-muted">
        {augmentation.queries.map((query, index) => (
          <li key={index} className="wrap-anywhere whitespace-pre-wrap">
            {query}
          </li>
        ))}
      </ul>
    </div>
  );
}

function Reranking({
  rerank,
}: {
  rerank: NonNullable<EnrichedQuery["rerank"]>;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <p className="flex flex-wrap items-center gap-2 wrap-anywhere">
        <span>
          Reranked {plural(rerank.candidates, "chunk")} with{" "}
          <span className="font-mono">{rerank.method}</span>
          {rerank.implementation !== rerank.method ? (
            <>
              {" "}
              (ran as <span className="font-mono">{rerank.implementation}</span>
              )
            </>
          ) : null}
        </span>
        {/* "retrivex" here is a built-in method, not the offline embedder. */}
        {rerank.provider !== "retrivex" ? (
          <ProviderBadge provider={rerank.provider} />
        ) : null}
        {rerank.status !== "ok" ? <StatusBadge status={rerank.status} /> : null}
      </p>
      {rerank.error ? (
        <p className="wrap-anywhere text-warn">{rerank.error}</p>
      ) : null}
      {rerank.notes.map((note, index) => (
        <p key={index} className="wrap-anywhere text-muted">
          {note}
        </p>
      ))}
    </div>
  );
}

/** The answer to one query: what ran, what it says about itself, and the chunks found. */
export function QueryResults({ answer }: { answer: EnrichedQuery }) {
  const { results, rerank, augmentation, metrics } = answer;
  // Where the reranker scored only some, the others' numbers are on another scale. Where it
  // scored none (it failed, or it only reorders), all are on the retrieval's.
  const mixed = results.some((result) => result.scores.rerank !== undefined);
  const unscored = (result: QueryResult) =>
    Boolean(rerank) && mixed && result.scores.rerank === undefined;
  const best = Math.max(
    0,
    ...results.filter((result) => !unscored(result)).map((r) => r.score),
  );
  const degraded = answer.status === "degraded";
  const coverage = metrics.index;

  return (
    <section
      aria-label="Query results"
      className="flex min-w-0 flex-col gap-3 text-13"
    >
      <h3 className="text-sm font-semibold wrap-anywhere">
        {plural(results.length, "result")} for “{answer.query}”
      </h3>
      <p className="flex flex-wrap items-center gap-2 text-muted">
        <span>
          Strategy <span className="font-mono">{answer.method}</span>, embedded
          with <span className="font-mono">{answer.embedding.model}</span>
        </span>
        <ProviderBadge provider={answer.embedding.provider} />
      </p>
      {degraded || answer.notes.length > 0 ? (
        <div
          className={cn(
            "rounded-md p-3",
            degraded ? "bg-warn-soft text-warn" : "bg-sunken text-muted",
          )}
        >
          {degraded ? (
            <p className="font-medium">
              Degraded: part of the search did not run as asked.
            </p>
          ) : null}
          {answer.notes.map((note, index) => (
            <p key={index} className="wrap-anywhere">
              {note}
            </p>
          ))}
        </div>
      ) : null}
      {coverage.embedded_chunks < coverage.total_chunks ? (
        <p className="text-warn">
          {coverage.embedded_chunks.toLocaleString("en-US")} of{" "}
          {plural(coverage.total_chunks, "chunk")} have a vector for this model.
        </p>
      ) : null}
      {augmentation ? <Rewrites augmentation={augmentation} /> : null}
      {rerank ? <Reranking rerank={rerank} /> : null}
      {results.length === 0 ? (
        <p>No chunk matched the query with these settings.</p>
      ) : (
        <ol className="flex min-w-0 flex-col gap-2">
          {results.map((result) => (
            <ResultItem
              key={result.chunk_id}
              result={result}
              best={best}
              unscored={unscored(result)}
            />
          ))}
        </ol>
      )}
      <p className="wrap-anywhere text-muted">{metrics.comparison_hint}</p>
      <TraceTable trace={answer.trace} />
    </section>
  );
}
