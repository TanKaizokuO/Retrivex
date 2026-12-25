"use client";

import { useEffect, useEffectEvent, useMemo, useRef, useState } from "react";

import { ProviderBadge } from "@/components/provider-badge";
import { ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Field, Textarea } from "@/components/ui/field";
import { TextChunkView } from "@/components/visualizer/text-chunk-view";
import { $api, api, toApiError } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import type { Vocabulary } from "@/lib/api/types";
import {
  formFromConfig,
  needsModel,
  validateChunkConfig,
  type ChunkSettings,
} from "@/lib/chunk-config";
import { CodePointText, type Span } from "@/lib/chunk-layout";
import { formatMs } from "@/lib/format";
import { useLatestRequest } from "@/lib/use-latest-request";

/** The longest text a preview takes, in characters (code points). */
const MAX_CHARS = 200_000;
const TEXT_DELAY = 500;
const SETTINGS_DELAY = 300;

export const SAMPLE_TEXT = [
  "Retrieval augmented generation answers a question from your own documents. The documents are cut into chunks, each chunk is turned into a vector, and the chunks closest to the question are given to a language model.",
  "Where the cuts fall matters. A chunk that ends in the middle of a sentence loses its meaning, and a chunk that covers three topics matches none of them well. Overlap repeats a little text so that a fact on a boundary is not split in two.",
  "Try other methods and sizes on the left and watch the colours move. Then paste a page of your own documents here.",
].join("\n\n");

interface Result {
  chunks: Span[];
  averageSize: number;
  ms: number;
  embeddingModel: string | null;
  contextProvider: string | null;
}

export interface LivePreviewProps {
  /** The method and the settings it reads, as `configFor` makes them. */
  config: ChunkSettings;
  /** With it, a button hands the previewed settings to the caller. */
  onApply?: (config: ChunkSettings) => void;
}

function Preview({
  vocabulary,
  config,
  onApply,
}: LivePreviewProps & { vocabulary: Vocabulary }) {
  const [typed, setTyped] = useState(SAMPLE_TEXT);
  const [selected, setSelected] = useState<{
    of: string;
    index: number;
  } | null>(null);
  const text = useMemo(() => new CodePointText(typed), [typed]);
  const configKey = JSON.stringify(config);
  // What an answer is about: these settings and this text.
  const key = useMemo(() => `${configKey}\n${typed}`, [configKey, typed]);
  const errors = validateChunkConfig(
    formFromConfig(config, vocabulary),
    vocabulary,
  );
  const invalid = Object.values(errors)[0];
  const problem = invalid
    ? `The settings are not valid: ${invalid.charAt(0).toLowerCase()}${invalid.slice(1)}.`
    : text.length > MAX_CHARS
      ? `The text has ${text.length.toLocaleString("en-US")} characters. A preview takes at most ${MAX_CHARS.toLocaleString("en-US")}.`
      : typed.trim() === ""
        ? "Type or paste some text."
        : null;
  // A method that may call a model is only run when asked.
  const manual = needsModel(vocabulary, config);

  const request = useLatestRequest<Result>();
  const current = request.key === key ? request : null;
  const result = current?.status === "done" ? current.data : null;

  const send = (delay: number) =>
    request.run(
      key,
      async (signal) => {
        const started = performance.now();
        const { data } = await api.POST("/api/v1/preview/chunking", {
          body: {
            text: typed,
            // The API fills in the settings that are not sent.
            config: config as components["schemas"]["ChunkConfig"],
          },
          signal,
        });
        const provider =
          data!.context?.provider ?? data!.chunks[0]?.metadata.context_provider;
        return {
          chunks: data!.chunks.map(({ start, end }) => ({ start, end })),
          averageSize: data!.metrics.avg_size,
          ms: performance.now() - started,
          embeddingModel: data!.embedding_model,
          contextProvider: typeof provider === "string" ? provider : null,
        };
      },
      { delay },
    );

  const before = useRef(typed);
  const update = useEffectEvent(() => {
    const delay = before.current === typed ? SETTINGS_DELAY : TEXT_DELAY;
    before.current = typed;
    if (request.status === "done" && request.key === key) return;
    if (problem === null && !manual) send(delay);
    else if (request.key !== null && request.key !== key) request.reset();
  });
  useEffect(() => update(), [key, problem, manual]);

  const chosen = selected?.of === key ? selected.index : null;
  const chunk = chosen === null ? undefined : result?.chunks[chosen];
  const length = chunk ? chunk.end - chunk.start : 0;

  return (
    <Card title="Live preview">
      <div className="flex min-w-0 flex-col gap-3">
        <Field
          label="Text to chunk"
          hint="The text is sent to be chunked and is not stored."
        >
          <Textarea
            rows={8}
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
          />
        </Field>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" onClick={() => setTyped(SAMPLE_TEXT)}>
            Reset
          </Button>
          {manual ? (
            <Button
              size="sm"
              variant="primary"
              loading={current?.status === "pending"}
              disabled={problem !== null}
              onClick={() => send(0)}
            >
              Run preview
            </Button>
          ) : null}
          {onApply ? (
            <Button
              size="sm"
              disabled={Boolean(invalid)}
              onClick={() => onApply(config)}
            >
              Use these settings
            </Button>
          ) : null}
        </div>
        {problem ? (
          <p role="alert" className="text-13 text-danger">
            {problem}
          </p>
        ) : current?.status === "error" ? (
          <>
            <ErrorState error={current.error} onRetry={() => send(0)} />
            {toApiError(current.error).retryAfter !== null ? (
              <p className="text-13">
                Try again in {toApiError(current.error).retryAfter} seconds.
              </p>
            ) : null}
          </>
        ) : result ? (
          <p
            role="status"
            className="flex flex-wrap items-center gap-2 text-13"
          >
            <span>
              {result.chunks.length.toLocaleString("en-US")}{" "}
              {result.chunks.length === 1 ? "chunk" : "chunks"}, average{" "}
              {Math.round(result.averageSize).toLocaleString("en-US")}{" "}
              characters, in {formatMs(result.ms)} including the network.
            </span>
            {result.embeddingModel?.startsWith("retrivex") ? (
              <ProviderBadge provider="retrivex" />
            ) : null}
            {result.contextProvider ? (
              <ProviderBadge provider={result.contextProvider} />
            ) : null}
          </p>
        ) : (
          <p role="status" className="text-13 text-muted">
            {manual && current?.status !== "pending"
              ? "This method can call a model. Press Run preview."
              : "Updating the preview"}
          </p>
        )}
        {result && problem === null ? (
          <>
            <TextChunkView
              text={text}
              chunks={result.chunks}
              selected={chosen}
              onSelect={(index) => setSelected({ of: key, index })}
              label="Preview of the typed text"
            />
            <p className="text-13 text-muted" aria-live="polite">
              {chunk
                ? `Chunk ${chosen! + 1}: ${length.toLocaleString("en-US")} characters, about ${Math.ceil(length / 4).toLocaleString("en-US")} tokens, from ${chunk.start} to ${chunk.end}.`
                : "Select a chunk to see its size."}
            </p>
          </>
        ) : null}
      </div>
    </Card>
  );
}

/**
 * Chunks typed text with the given settings, shortly after either changes. Independent of the
 * page it is on; it needs only the query client.
 */
export function LivePreview(props: LivePreviewProps) {
  const vocabulary = $api.useQuery(
    "get",
    "/api/v1/vocabulary",
    {},
    { staleTime: Infinity },
  );
  if (vocabulary.data) {
    return <Preview vocabulary={vocabulary.data} {...props} />;
  }
  return vocabulary.isError ? (
    <ErrorState
      error={vocabulary.error}
      onRetry={() => void vocabulary.refetch()}
    />
  ) : (
    <LoadingState label="Loading chunking settings" />
  );
}
