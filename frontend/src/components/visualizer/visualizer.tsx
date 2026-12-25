"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  Activity,
  useEffect,
  useEffectEvent,
  useMemo,
  useRef,
  useState,
} from "react";

import { ProviderBadge } from "@/components/provider-badge";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  NotFoundState,
} from "@/components/states";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Tabs } from "@/components/ui/tabs";
import { toast } from "@/components/ui/toast";
import { ChunkConfigPanel } from "@/components/visualizer/chunk-config-panel";
import {
  ChunkDetail,
  chunksMatch,
  type ShownChunk,
} from "@/components/visualizer/chunk-detail";
import { DocumentPicker } from "@/components/visualizer/document-picker";
import { LivePreview } from "@/components/visualizer/live-preview";
import { ProjectChunkRun } from "@/components/visualizer/project-chunk-run";
import { TextChunkView } from "@/components/visualizer/text-chunk-view";
import { $api, api, ApiError, toApiError } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import type { Chunk, DocumentDetail, Vocabulary } from "@/lib/api/types";
import {
  chunkers,
  configFor,
  defaultForm,
  methodLabel,
  needsModel,
  paramsOf,
  parseVisualizerParams,
  validateChunkConfig,
  visualizerUrl,
  type ChunkConfigForm,
  type ChunkSettings,
  type VisualizerParams,
} from "@/lib/chunk-config";
import { CodePointText } from "@/lib/chunk-layout";
import { BUILDER_READY } from "@/lib/features";
import { formatMs } from "@/lib/format";
import { buildLinearGraph } from "@/lib/pipeline-graph";
import { pipelineName, useCreatePipeline } from "@/lib/use-create-pipeline";
import { useLatestRequest } from "@/lib/use-latest-request";

/** The longest text a preview takes, in characters (code points). */
export const MAX_PREVIEW_CHARS = 200_000;

const NO_CHUNKS: ShownChunk[] = [];

const chunkCount = (n: number) =>
  `${n.toLocaleString("en-US")} ${n === 1 ? "chunk" : "chunks"}`;

/** Every page of a document's stored chunks, four requests at a time. */
async function readStored(documentId: string, signal: AbortSignal) {
  const get = async (page: number) =>
    (
      await api.GET("/api/v1/documents/{document_id}/chunks", {
        params: {
          path: { document_id: documentId },
          query: { page, per_page: 100 },
        },
        signal,
      })
    ).data!;
  const first = await get(1);
  const items: Chunk[] = [...first.items];
  const pages = Math.ceil(first.total / 100);
  for (let from = 2; from <= pages; from += 4) {
    const numbers = Array.from(
      { length: Math.min(4, pages - from + 1) },
      (_, i) => from + i,
    );
    for (const page of await Promise.all(numbers.map(get))) {
      items.push(...page.items);
    }
  }
  // A run that replaced the chunks between two pages would mix two sets of them.
  if (
    items.length !== first.total ||
    new Set(items.map((chunk) => chunk.id)).size !== items.length
  ) {
    throw new ApiError({
      status: 0,
      code: "CHANGED",
      message: "The chunks changed while they were read. Try again.",
    });
  }
  return items;
}

/** What the stored chunks were made with, and whether the panel shows the same. */
function StoredNote({
  vocabulary,
  chunk,
  config,
}: {
  vocabulary: Vocabulary;
  chunk: Chunk;
  config: ChunkSettings;
}) {
  const listed = paramsOf(vocabulary, config.method);
  const method = chunk.chunking_method;
  const made = paramsOf(vocabulary, method);
  const base = chunk.metadata.base_method;
  const differs =
    method !== config.method ||
    chunk.chunk_size !== config.chunk_size ||
    (listed.includes("overlap") && chunk.chunk_overlap !== config.overlap) ||
    (listed.includes("base_method") && base !== config.base_method);
  const unrecorded = made.some((param) =>
    ["threshold_percentile", "min_chunk_size", "window_size"].includes(param),
  );
  return (
    <>
      <p>
        Stored chunks, made with {methodLabel(vocabulary, method)}
        {typeof base === "string"
          ? ` over ${methodLabel(vocabulary, base)}`
          : ""}
        , {chunk.chunk_size} characters
        {made.includes("overlap") ? `, overlap ${chunk.chunk_overlap}` : ""}.
        Their positions count in the text extracted from the file.
      </p>
      {differs ? (
        <p className="text-warn">
          The panel shows other settings than these chunks were made with.
        </p>
      ) : unrecorded ? (
        <p className="text-muted">
          The method&apos;s other settings are not recorded with stored chunks.
        </p>
      ) : null}
    </>
  );
}

interface PreviewResult {
  chunks: ShownChunk[];
  ms: number;
  embeddingModel: string | null;
  contextProvider: string | null;
}

/**
 * This page's search params. Next keeps a page that was left mounted and hidden, and shows it the
 * params of the page that is open: those are not ours, and would empty what is kept.
 */
function useOwnSearch(): string {
  const here = usePathname() === "/visualizer";
  const search = useSearchParams().toString();
  const [own, setOwn] = useState(search);
  if (here && own !== search) setOwn(search);
  return here ? search : own;
}

interface StageProps {
  vocabulary: Vocabulary;
  search: string;
  params: VisualizerParams;
  form: ChunkConfigForm;
  onFormChange: (form: ChunkConfigForm) => void;
  tab: string;
}

/**
 * Everything that belongs to one document: the caller keys it by the document id, so nothing of
 * another document can be on screen.
 */
function Stage({
  vocabulary,
  search,
  params,
  form,
  onFormChange,
  tab,
}: StageProps) {
  const router = useRouter();
  const { documentId } = params;
  const errors = validateChunkConfig(form, vocabulary);
  const valid = Object.keys(errors).length === 0;
  const config = configFor(form.method, form, vocabulary);
  const configKey = JSON.stringify(config);

  const query = $api.useQuery(
    "get",
    "/api/v1/documents/{document_id}",
    { params: { path: { document_id: documentId ?? "" } } },
    {
      enabled: documentId !== null,
      // Look again while the text is being extracted.
      refetchInterval: ({ state }) => {
        const status = (state.data as DocumentDetail | undefined)?.status;
        return status === "pending" || status === "processing" ? 2000 : false;
      },
    },
  );
  const document = documentId ? query.data : undefined;
  const extracted = document?.extracted_text ?? "";
  const text = useMemo(() => new CodePointText(extracted), [extracted]);
  const usable = document?.status === "ready" && extracted !== "";
  const isLong = text.length > MAX_PREVIEW_CHARS;

  // Stored chunks until a preview is asked for; a long document has no preview.
  const [asked, setAsked] = useState<"stored" | "preview">("stored");
  const view = isLong ? "stored" : asked;
  const hasStored = (document?.chunk_count ?? 0) > 0;
  const stored = useQuery({
    queryKey: [
      "get",
      "/api/v1/documents/{document_id}/chunks",
      { documentId, count: document?.chunk_count, at: document?.updated_at },
    ],
    queryFn: ({ signal }) => readStored(documentId!, signal),
    enabled: usable && hasStored && view === "stored",
    placeholderData: keepPreviousData,
    // Read again on each visit (another page may have chunked), not on every tab switch.
    staleTime: 0,
    refetchOnWindowFocus: false,
  });
  const storedChunks = useMemo(
    () =>
      stored.data?.map((chunk): ShownChunk => ({
        id: chunk.id,
        start: chunk.start_char,
        end: chunk.end_char,
        text: chunk.text,
        tokenCount: chunk.token_count,
        metadata: chunk.metadata,
      })),
    [stored.data],
  );

  const preview = useLatestRequest<PreviewResult>();
  const { key: previewKey, reset: resetPreview } = preview;
  // An answer for other settings is not shown, and a request for them is dropped.
  const current = previewKey === configKey ? preview : null;
  useEffect(() => {
    if (previewKey !== null && previewKey !== configKey) resetPreview();
  }, [previewKey, configKey, resetPreview]);

  const found =
    view === "stored"
      ? hasStored
        ? storedChunks
        : undefined
      : current?.status === "done"
        ? current.data.chunks
        : undefined;
  const fits = useMemo(() => !found || chunksMatch(text, found), [text, found]);
  const chunks = found && fits && usable ? found : NO_CHUNKS;

  // A selection belongs to the chunks and settings it was made on.
  const [pick, setPick] = useState<{
    of: ShownChunk[];
    config: string;
    index: number;
  } | null>(null);
  const selected =
    pick?.of === chunks && pick.config === configKey ? pick.index : null;
  const select = (index: number) =>
    setPick({ of: chunks, config: configKey, index });

  const runPreview = () => {
    if (!usable || isLong || !valid) return;
    setAsked("preview");
    setPick(null);
    setNote(null);
    preview.run(
      configKey,
      async (signal) => {
        const started = performance.now();
        const { data } = await api.POST("/api/v1/preview/chunking", {
          body: {
            document_id: documentId,
            // The API fills in the settings that are not sent.
            config: config as components["schemas"]["ChunkConfig"],
          },
          signal,
        });
        const first = data!.chunks[0]?.metadata;
        const provider = data!.context?.provider ?? first?.context_provider;
        return {
          chunks: data!.chunks.map((chunk) => ({
            id: chunk.id,
            start: chunk.start,
            end: chunk.end,
            text: chunk.text,
            tokenCount: null,
            metadata: chunk.metadata,
          })),
          ms: performance.now() - started,
          embeddingModel: data!.embedding_model,
          contextProvider: typeof provider === "string" ? provider : null,
        };
      },
      {
        onSuccess: (result) =>
          toast.success(
            `${chunkCount(result.chunks.length)} in ${formatMs(result.ms)}, including the network`,
          ),
      },
    );
  };

  // `autorun=1`: once, when the document can be read; then the flag leaves the URL.
  const ran = useRef(false);
  // Why `autorun` ran nothing. It is about the settings it was said of, until something is run.
  const [note, setNote] = useState<{ config: string; why: string } | null>(
    null,
  );
  const notRun = note?.config === configKey ? note.why : null;
  const setNotRun = (why: string) => setNote({ config: configKey, why });
  const autorun = useEffectEvent(() => {
    if (ran.current) return;
    ran.current = true;
    const rest = new URLSearchParams(search);
    rest.delete("autorun");
    router.replace(`/visualizer?${rest}`, { scroll: false });
    if (!usable) return;
    if (isLong) {
      setNotRun("A long document is only chunked when you ask for it.");
    } else if (!valid) {
      setNotRun("The settings are not valid, so nothing was run.");
    } else if (needsModel(vocabulary, config)) {
      setNotRun(
        "This method can call a model, so it was not run by itself. Press Run chunking.",
      );
    } else {
      runPreview();
    }
  });
  const settled =
    document !== undefined &&
    document.status !== "pending" &&
    document.status !== "processing";
  useEffect(() => {
    if (!params.autorun) {
      ran.current = false;
      return;
    }
    if (!settled) return;
    // A timer, so that an effect run twice asks once.
    const timer = setTimeout(autorun, 0);
    return () => clearTimeout(timer);
  }, [params.autorun, settled]);

  const builder = useCreatePipeline();
  const build = () => {
    if (!document || !usable || !valid) return;
    const { method, ...settings } = config;
    builder.create({
      name: pipelineName(document.original_filename),
      projectId: document.project_id,
      graph: buildLinearGraph({
        source: { mode: "documents", document_ids: [document.id] },
        chunker: { primary: method, ...settings },
        reranker: null,
        settings: { origin: { kind: "visualizer", ref: document.id } },
      }),
    });
  };

  const notFound =
    documentId !== null &&
    query.isError &&
    toApiError(query.error).status === 404;

  const actions = () => {
    if (tab !== "document") return null;
    if (!documentId || !usable) {
      return (
        <Button variant="primary" className="self-start" disabled>
          Run chunking
        </Button>
      );
    }
    if (isLong) {
      return (
        <>
          <p className="text-13 text-muted">
            This document has {text.length.toLocaleString("en-US")} characters.
            A preview takes at most {MAX_PREVIEW_CHARS.toLocaleString("en-US")}.
          </p>
          {document.project_id ? (
            <ProjectChunkRun
              projectId={document.project_id}
              config={config}
              valid={valid}
              onFinished={() => {
                setPick(null);
                setNote(null);
              }}
            />
          ) : (
            <>
              <Button variant="primary" className="self-start" disabled>
                Run chunking
              </Button>
              <p className="text-13 text-muted">
                A longer document is chunked as part of its project, and this
                one is in no project. Upload it into a project to chunk it.
              </p>
            </>
          )}
        </>
      );
    }
    return (
      <Button
        variant="primary"
        className="self-start"
        loading={current?.status === "pending"}
        disabled={!valid}
        onClick={runPreview}
      >
        Run chunking
      </Button>
    );
  };

  const status = () => {
    if (!fits) {
      return (
        <p role="alert" className="text-danger">
          These chunks do not fit the text shown here, which may have been
          processed again since. Run chunking again.{" "}
          <button
            type="button"
            className="link cursor-pointer"
            onClick={() => {
              void query.refetch();
              if (view === "stored") void stored.refetch();
            }}
          >
            Reload the document
          </button>
        </p>
      );
    }
    if (view === "stored") {
      if (!hasStored) {
        return (
          <p className="text-muted">
            This document has no stored chunks. Run chunking to see chunks.
          </p>
        );
      }
      if (stored.isError && !stored.data) {
        return (
          <ErrorState
            error={stored.error}
            onRetry={() => void stored.refetch()}
          />
        );
      }
      return stored.data?.length ? (
        <StoredNote
          vocabulary={vocabulary}
          chunk={stored.data[0]}
          config={config}
        />
      ) : (
        <p role="status" className="text-muted">
          Loading the stored chunks
        </p>
      );
    }
    if (current?.status === "pending") {
      return (
        <p role="status" className="text-muted">
          Chunking
        </p>
      );
    }
    if (current?.status === "error") {
      const failure = toApiError(current.error);
      return (
        <>
          <ErrorState error={current.error} onRetry={runPreview} />
          {failure.retryAfter !== null ? (
            <p>Try again in {failure.retryAfter} seconds.</p>
          ) : null}
        </>
      );
    }
    if (current?.status === "done") {
      const { ms, embeddingModel, contextProvider } = current.data;
      return (
        <p className="flex flex-wrap items-center gap-2">
          <span>
            Preview, not stored. Chunked in {formatMs(ms)}, including the
            network.
          </span>
          {embeddingModel?.startsWith("retrivex") ? (
            <ProviderBadge provider="retrivex" />
          ) : null}
          {contextProvider ? (
            <ProviderBadge provider={contextProvider} />
          ) : null}
        </p>
      );
    }
    return (
      <p className="text-muted">
        Run chunking to see chunks with these settings.
      </p>
    );
  };

  const centre = () => {
    if (documentId === null) {
      return (
        <EmptyState
          title="Choose a document"
          body="Its extracted text is shown with its chunks in colour."
          action={
            <div className="w-64 max-w-full text-left">
              <DocumentPicker
                value={null}
                onPick={(id) => router.push(visualizerUrl({ documentId: id }))}
              />
            </div>
          }
        />
      );
    }
    if (notFound) {
      return (
        <NotFoundState
          what="Document"
          href="/visualizer"
          linkLabel="Choose another document"
        />
      );
    }
    if (!document) {
      return query.isError ? (
        <ErrorState error={query.error} onRetry={() => void query.refetch()} />
      ) : (
        <LoadingState label="Loading the document" />
      );
    }
    if (!usable) {
      return (
        <Card title={document.original_filename}>
          <div className="flex min-w-0 flex-col items-start gap-2">
            <StatusBadge status={document.status} />
            <p className="wrap-anywhere">
              {document.status === "failed"
                ? `Text extraction failed. ${document.error ?? ""}`
                : document.status === "ready"
                  ? "No text was found in this document."
                  : "The text is still being extracted. This page looks again by itself."}
            </p>
          </div>
        </Card>
      );
    }
    return (
      <div className="flex min-w-0 flex-col gap-3">
        <ul className="flex min-w-0 flex-wrap gap-2 text-xs">
          <li className="rounded-sm bg-sunken px-2 py-0.5 font-medium wrap-anywhere">
            {document.original_filename}
          </li>
          <li className="rounded-sm bg-sunken px-2 py-0.5 font-mono tabular-nums">
            {chunkCount(chunks.length)}
          </li>
          <li className="rounded-sm bg-accent-soft px-2 py-0.5 font-mono text-accent tabular-nums">
            {selected === null
              ? "No chunk selected"
              : `Chunk ${selected + 1} selected`}
          </li>
        </ul>
        <div className="flex min-w-0 flex-col gap-1 text-13">
          {status()}
          {notRun && !current ? <p className="text-warn">{notRun}</p> : null}
          {view === "preview" && hasStored && !current ? (
            <Button
              size="sm"
              className="self-start"
              onClick={() => setAsked("stored")}
            >
              Show stored chunks
            </Button>
          ) : null}
        </div>
        <TextChunkView
          text={text}
          chunks={chunks}
          selected={selected}
          onSelect={select}
          label={`Text of ${document.original_filename}`}
        />
      </div>
    );
  };

  const wide = documentId === null || notFound || !usable;

  return (
    <>
      <div className="flex min-w-0 flex-col gap-4 rounded-md border border-border bg-surface p-4">
        {documentId !== null && tab === "document" ? (
          <DocumentPicker
            value={documentId}
            currentName={document?.original_filename}
            onPick={(id) => router.push(visualizerUrl({ documentId: id }))}
          />
        ) : null}
        <ChunkConfigPanel
          vocabulary={vocabulary}
          form={form}
          errors={errors}
          onChange={onFormChange}
        />
        {actions()}
        {BUILDER_READY && tab === "document" && documentId !== null ? (
          <Button
            className="self-start"
            loading={builder.isPending}
            disabled={!usable || !valid}
            onClick={build}
          >
            Build pipeline
          </Button>
        ) : null}
      </div>
      <Activity mode={tab === "document" ? "visible" : "hidden"}>
        <div className={wide ? "min-w-0 lg:col-span-2" : "min-w-0"}>
          {centre()}
        </div>
        {wide ? null : (
          <ChunkDetail chunks={chunks} selected={selected} onSelect={select} />
        )}
      </Activity>
    </>
  );
}

function Workbench({ vocabulary }: { vocabulary: Vocabulary }) {
  const search = useOwnSearch();
  const params = parseVisualizerParams(
    new URLSearchParams(search),
    chunkers(vocabulary).map((t) => t.id),
  );
  const fromUrl = (form: ChunkConfigForm): ChunkConfigForm => ({
    ...form,
    method: params.method ?? form.method,
    chunk_size: params.size === null ? form.chunk_size : String(params.size),
    overlap: params.overlap === null ? form.overlap : String(params.overlap),
  });
  // The fields follow the link's values when they change, and keep what was typed otherwise.
  const urlKey = `${params.method}|${params.size}|${params.overlap}`;
  const [settings, setSettings] = useState(() => ({
    urlKey,
    form: fromUrl(defaultForm(vocabulary)),
  }));
  if (settings.urlKey !== urlKey) {
    setSettings({ urlKey, form: fromUrl(settings.form) });
  }
  const { form } = settings;
  const setForm = (next: ChunkConfigForm) =>
    setSettings({ urlKey, form: next });

  const [tab, setTab] = useState("document");
  // The typed text is kept while the other tab is shown, once there is one.
  const [typed, setTyped] = useState(false);
  const choose = (next: string) => {
    setTab(next);
    if (next === "text") setTyped(true);
  };

  return (
    <div className="flex min-w-0 flex-col gap-3">
      {params.problems.length > 0 ? (
        <ul role="status" className="rounded-md bg-warn-soft p-3 text-warn">
          {params.problems.map((problem) => (
            <li key={problem}>{problem}</li>
          ))}
        </ul>
      ) : null}
      <Tabs
        value={tab}
        onValueChange={choose}
        items={[
          { value: "document", label: "Document" },
          { value: "text", label: "Typed text" },
        ]}
      >
        <div className="grid min-w-0 grid-cols-1 items-start gap-4 lg:grid-cols-[17rem_minmax(0,1fr)_18rem]">
          <Stage
            key={params.documentId ?? ""}
            vocabulary={vocabulary}
            search={search}
            params={params}
            form={form}
            onFormChange={setForm}
            tab={tab}
          />
          {typed ? (
            <Activity mode={tab === "text" ? "visible" : "hidden"}>
              <div className="min-w-0 lg:col-span-2">
                <LivePreview
                  config={configFor(form.method, form, vocabulary)}
                />
              </div>
            </Activity>
          ) : null}
        </div>
      </Tabs>
    </div>
  );
}

/** A document's text with its chunks, and any chunker to try on it. */
export function Visualizer() {
  const vocabulary = $api.useQuery(
    "get",
    "/api/v1/vocabulary",
    {},
    { staleTime: Infinity },
  );
  if (vocabulary.data) return <Workbench vocabulary={vocabulary.data} />;
  return vocabulary.isError ? (
    <ErrorState
      error={vocabulary.error}
      onRetry={() => void vocabulary.refetch()}
    />
  ) : (
    <LoadingState label="Loading chunking settings" />
  );
}
