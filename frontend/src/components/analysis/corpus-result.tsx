"use client";

import type { ReactNode } from "react";

import { confidenceText } from "@/components/analysis/analysis-report";
import { ProviderBadge } from "@/components/provider-badge";
import { Facts, labelOf, spaced } from "@/components/project/facts";
import { StatusBadge } from "@/components/status-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Table, Td, Th } from "@/components/ui/table";
import { $api } from "@/lib/api/client";
import type { CorpusAnalysis, Vocabulary } from "@/lib/api/types";

/** Files listed in the breakdown; failed ones come first, so they are the last to be cut. */
export const ROWS_SHOWN = 200;

const count = (value: number) =>
  Number.isFinite(value) ? value.toLocaleString("en-US") : "Not available";

function Recommended({
  result,
  vocabulary,
}: {
  result: CorpusAnalysis;
  vocabulary: Vocabulary | undefined;
}) {
  const advice = result.pipeline_recommendation;
  if (advice && advice.status !== "ok") {
    return (
      <p role="alert" className="wrap-anywhere text-danger">
        No recommendation could be made:{" "}
        {("error" in advice && advice.error) || "no reason was given"}
      </p>
    );
  }
  const { choices } = result;
  if (!choices) return <p className="text-muted">No recommendation.</p>;
  const { chunking, retrieval, reranking, embedding_model } = choices;
  const embedder =
    vocabulary?.stages.embedding?.find((t) => t.id === embedding_model)
      ?.label ?? embedding_model;
  return (
    <>
      <Facts
        items={[
          ["Chunking", labelOf(vocabulary, "chunking", chunking.method)],
          ["Chunk size", `${count(chunking.chunk_size)} characters`],
          [
            "Overlap",
            chunking.overlap ? `${count(chunking.overlap)} characters` : "None",
          ],
          [
            "Embedding",
            <span key="embedding" className="flex flex-wrap items-center gap-2">
              {embedder}
              {embedding_model.startsWith("retrivex") ? (
                <ProviderBadge provider="retrivex" />
              ) : null}
            </span>,
          ],
          [
            "Retrieval",
            retrieval.augmentation
              ? `${labelOf(vocabulary, "retrieval", retrieval.strategy)}, with ${spaced(retrieval.augmentation)}`
              : labelOf(vocabulary, "retrieval", retrieval.strategy),
          ],
          [
            "Reranking",
            reranking
              ? labelOf(vocabulary, "reranking", reranking.method)
              : "None",
          ],
        ]}
      />
      {result.reasoning ? (
        <p className="wrap-anywhere">{result.reasoning}</p>
      ) : null}
      {advice && "warnings" in advice
        ? advice.warnings.map((warning, index) => (
            <p key={index} className="wrap-anywhere text-warn">
              {warning}
            </p>
          ))
        : null}
      <p className="text-xs text-muted">
        Chosen by fixed rules from the files&apos; statistics, not by a model,
        and not measured on these files.
      </p>
    </>
  );
}

/** The corpus card: what was analysed, what is recommended, and each file's outcome. */
export function CorpusResult({
  result,
  onDismiss,
  onSave,
  onBuild,
  busy,
  children,
}: {
  result: CorpusAnalysis;
  onDismiss: () => void;
  /** Left out when there is nothing to save, or it is saved already. */
  onSave?: () => void;
  /** Left out while there is no pipeline builder or nothing to build from. */
  onBuild?: () => void;
  busy: "save" | "build" | null;
  /** How a save went, under the actions. */
  children?: ReactNode;
}) {
  const vocabulary = $api.useQuery(
    "get",
    "/api/v1/vocabulary",
    {},
    { staleTime: Infinity },
  ).data;
  const failed = result.status === "failed";
  const analysed = result.files.filter((file) => file.status === "ok");
  const types = new Map<string, number>();
  for (const file of analysed) {
    const type = file.document_type ? spaced(file.document_type) : "unknown";
    types.set(type, (types.get(type) ?? 0) + 1);
  }
  const found = [
    result.structure?.has_headings && "Headings",
    result.structure?.has_tables && "Tables",
    result.structure?.has_code_blocks && "Code",
  ].filter((label): label is string => Boolean(label));
  const rows = [...result.files].sort(
    (a, b) => Number(a.status === "ok") - Number(b.status === "ok"),
  );

  return (
    <Card title="Corpus analysis">
      <div className="flex min-w-0 flex-col gap-4">
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status={result.status} />
          {failed ? (
            <p role="alert" className="wrap-anywhere text-danger">
              {result.error ?? "No file could be analysed"}
            </p>
          ) : null}
        </div>
        <Facts
          items={[
            ["Files", count(result.file_count)],
            ["Analysed", count(result.analyzed_count)],
            ["Failed", count(result.failed_count)],
            [
              "Main type",
              result.document_type
                ? spaced(result.document_type)
                : "Not available",
            ],
            ["Type confidence", confidenceText(result.confidence_score)],
            [
              "Files per type",
              [...types]
                .sort((a, b) => b[1] - a[1])
                .map(([type, n]) => `${type}: ${n}`)
                .join(", ") || "None",
            ],
            [
              "Found",
              found.length ? (
                <span key="found" className="flex flex-wrap gap-1">
                  {found.map((label) => (
                    <Badge key={label}>{label}</Badge>
                  ))}
                </span>
              ) : (
                "No headings, tables or code"
              ),
            ],
          ]}
        />
        {failed ? null : (
          <section className="flex min-w-0 flex-col gap-2">
            <h3 className="font-semibold">Recommendation</h3>
            <Recommended result={result} vocabulary={vocabulary} />
          </section>
        )}
        <div className="flex flex-wrap gap-2">
          {!failed && onSave ? (
            <Button
              variant="primary"
              loading={busy === "save"}
              disabled={busy === "build"}
              onClick={onSave}
            >
              Save as project
            </Button>
          ) : null}
          {!failed && onBuild ? (
            <Button
              loading={busy === "build"}
              disabled={busy === "save"}
              onClick={onBuild}
            >
              Build pipeline
            </Button>
          ) : null}
          <Button variant="ghost" disabled={busy !== null} onClick={onDismiss}>
            Dismiss
          </Button>
        </div>
        {children}
        <section className="flex min-w-0 flex-col gap-2">
          <h3 className="font-semibold">Files</h3>
          <Table aria-label="Files analysed">
            <thead>
              <tr>
                <Th>File</Th>
                <Th>Result</Th>
                <Th>Type</Th>
                <Th numeric>Confidence</Th>
              </tr>
            </thead>
            <tbody>
              {rows.slice(0, ROWS_SHOWN).map((file, index) => (
                <tr key={index}>
                  <Td className="min-w-32 wrap-anywhere">{file.filename}</Td>
                  <Td className="min-w-32 wrap-anywhere">
                    {file.status === "ok" ? (
                      "Done"
                    ) : (
                      <span className="text-danger">Error: {file.error}</span>
                    )}
                  </Td>
                  <Td>
                    {file.document_type
                      ? spaced(file.document_type)
                      : "Not available"}
                  </Td>
                  <Td numeric>{confidenceText(file.confidence_score)}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
          {rows.length > ROWS_SHOWN ? (
            <p className="text-xs text-muted">
              Showing {ROWS_SHOWN} of {count(rows.length)} files, failed ones
              first.
            </p>
          ) : null}
        </section>
      </div>
    </Card>
  );
}
