"use client";

import { Facts, labelOf, spaced } from "@/components/project/facts";
import { Refusal } from "@/components/project/refusal";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { $api } from "@/lib/api/client";
import type { ApiError } from "@/lib/api/errors";
import type { FileAnalysis } from "@/lib/api/types";
import { VISUALIZER_READY } from "@/lib/features";
import { formatPercent } from "@/lib/format";

const NONE = "N/A";

/** A measured figure: a zero or missing one says so. */
function measured(
  value: number | null | undefined,
  show: (value: number) => string,
): string {
  return typeof value === "number" && Number.isFinite(value) && value !== 0
    ? show(value)
    : NONE;
}

/** How sure the classification is; a missing one is "Not available". */
export function confidenceText(value: number | null | undefined): string {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return "Not available";
  }
  return measured(value, formatPercent);
}

const yesNo = (value: boolean | undefined) =>
  value === undefined ? NONE : value ? "Yes" : "No";

/** What one file's analysis found, and the way on to the visualizer. */
export function AnalysisReport({
  analysis,
  onContinue,
  onDismiss,
  continuing,
  uploadError,
  onCloseAutoFocus,
}: {
  analysis: FileAnalysis;
  onContinue: () => void;
  onDismiss: () => void;
  continuing: boolean;
  /** Why "Continue to the visualizer" did not get the file uploaded. */
  uploadError: ApiError | null;
  /** For a caller whose opening control is gone by the time the dialog closes. */
  onCloseAutoFocus?: (event: Event) => void;
}) {
  const vocabulary = $api.useQuery(
    "get",
    "/api/v1/vocabulary",
    {},
    { staleTime: Infinity },
  ).data;
  const {
    structure,
    density,
    choices,
    pipeline_recommendation: advice,
  } = analysis;
  const refused =
    advice && advice.status !== "ok"
      ? ("error" in advice ? advice.error : null) || "No reason was given"
      : null;
  const chunking = refused ? null : choices?.chunking;
  const canContinue = VISUALIZER_READY && Boolean(chunking);

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onDismiss();
      }}
      size="lg"
      {...(onCloseAutoFocus ? { onCloseAutoFocus } : {})}
      title={
        <span className="wrap-anywhere">Analysis of {analysis.filename}</span>
      }
      footer={
        <>
          {uploadError ? (
            <div className="w-full min-w-0">
              <Refusal error={uploadError} />
            </div>
          ) : null}
          <Button onClick={onDismiss}>Dismiss</Button>
          {canContinue ? (
            <Button variant="primary" loading={continuing} onClick={onContinue}>
              {continuing ? "Uploading..." : "Continue to the visualizer"}
            </Button>
          ) : null}
        </>
      }
    >
      <div className="flex min-w-0 flex-col gap-4">
        <section className="flex flex-col gap-2">
          <h3 className="font-semibold">Document</h3>
          <Facts
            items={[
              [
                "Type",
                analysis.document_type ? spaced(analysis.document_type) : NONE,
              ],
              ["Type confidence", confidenceText(analysis.confidence_score)],
              ["Structure depth", measured(structure?.hierarchy_depth, String)],
              ["Headings", yesNo(structure?.has_headings)],
              ["Tables", yesNo(structure?.has_tables)],
              ["Code", yesNo(structure?.has_code_blocks)],
              [
                "Average paragraph length",
                measured(structure?.avg_paragraph_length, (n) => `${n} words`),
              ],
              [
                "Average sentence length",
                measured(density?.avg_sentence_length, (n) => `${n} words`),
              ],
              [
                "Vocabulary richness",
                measured(density?.vocabulary_richness, formatPercent),
              ],
              [
                "Technical term density",
                measured(density?.technical_term_density, formatPercent),
              ],
            ]}
          />
          <p className="text-xs text-muted">
            Vocabulary richness is the share of different words, and technical
            term density the share of words longer than 12 characters, both in
            the first 2,000 characters.
          </p>
        </section>
        <section className="flex min-w-0 flex-col gap-2">
          <h3 className="font-semibold">Recommended chunking</h3>
          {refused ? (
            <p role="alert" className="wrap-anywhere text-danger">
              No recommendation could be made: {refused}. There are no settings
              to continue with.
            </p>
          ) : (
            <>
              <Facts
                items={[
                  [
                    "Method",
                    chunking
                      ? labelOf(vocabulary, "chunking", chunking.method)
                      : NONE,
                  ],
                  [
                    "Chunk size",
                    measured(chunking?.chunk_size, (n) => `${n} characters`),
                  ],
                  [
                    "Overlap",
                    measured(chunking?.overlap, (n) => `${n} characters`),
                  ],
                ]}
              />
              <p className="wrap-anywhere">{analysis.reasoning || NONE}</p>
              <p className="text-xs text-muted">
                Chosen by fixed rules from these figures, not by a model, and
                not measured on this file.
              </p>
            </>
          )}
        </section>
        {canContinue ? (
          <p className="text-xs text-muted">
            The analysis stored nothing. Continuing uploads the file to your
            account.
          </p>
        ) : null}
      </div>
    </Dialog>
  );
}
