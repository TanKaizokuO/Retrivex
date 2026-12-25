/** A fake API for the visualizer: the vocabulary as the backend's registry has it. */
import type { DocumentDetail, Vocabulary } from "@/lib/api/types";
import { failure, json } from "@/test/fixtures/auth";
import { fileTypes, limits } from "@/test/fixtures/vocabulary";

const SIZES = ["chunk_size", "overlap"];

const chunker = (
  id: string,
  params: string[],
  over: Record<string, unknown> = {},
) => ({
  id,
  label: (id.charAt(0).toUpperCase() + id.slice(1)).replaceAll("_", " "),
  stage: "chunking",
  origin: "registry",
  available: true,
  needs_llm: false,
  needs_embedder: false,
  reason: null,
  description: "",
  status: "available",
  aliases: [],
  executes_as: id,
  params,
  ...over,
});

export const vocabulary = {
  limits,
  file_types: fileTypes,
  defaults: {
    chunk_size: 512,
    overlap: 50,
    embedding_model: "retrivex-hash-384",
  },
  stages: {
    chunking: [
      chunker("fixed", SIZES),
      chunker("sentence", SIZES),
      chunker("paragraph", SIZES),
      chunker("recursive", SIZES),
      chunker("heading_based", SIZES),
      chunker("code_aware", SIZES),
      chunker("sentence_window", [
        "window_size",
        "window_overlap",
        "chunk_size",
      ]),
      chunker(
        "semantic",
        ["threshold_percentile", "min_chunk_size", "window_size", "chunk_size"],
        { needs_embedder: true },
      ),
      chunker("contextual", ["base_method", ...SIZES], { needs_llm: true }),
      chunker("parent_child", [], { origin: "recommender" }),
      chunker("summary_augmented", [], { origin: "recommender" }),
      chunker("formula_preserving", [], { origin: "recommender" }),
    ],
  },
} as unknown as Vocabulary;

export const DOC = "11111111-1111-4111-8111-111111111111";
export const OTHER = "22222222-2222-4222-8222-222222222222";

export function documentDetail(
  text: string | null,
  over: Partial<DocumentDetail> = {},
): DocumentDetail {
  return {
    id: DOC,
    project_id: "p1",
    filename: "a.txt",
    original_filename: "a.txt",
    file_type: "txt",
    file_size_bytes: 10,
    sha256: null,
    page_count: null,
    status: "ready",
    error: null,
    is_processed: true,
    metadata: {},
    chunk_count: 0,
    created_at: "2026-01-02T03:04:05Z",
    updated_at: "2026-01-02T03:04:05Z",
    extracted_text: text,
    ...over,
  };
}

/** Chunks of `size` code points each, as the API would answer them. */
export function previewOf(text: string, size: number) {
  const points = Array.from(text);
  const chunks = [];
  for (let start = 0; start < points.length; start += size) {
    const end = Math.min(start + size, points.length);
    chunks.push({
      id: `preview_${chunks.length}`,
      text: points.slice(start, end).join(""),
      start,
      end,
      metadata: {},
    });
  }
  return {
    chunks,
    metrics: {
      count: chunks.length,
      avg_size: size,
      min: size,
      max: size,
      coverage: 1,
    },
    method: "recursive",
    embedding_model: null,
    context: null,
  };
}

export function storedChunks(text: string, size: number, method = "recursive") {
  return previewOf(text, size).chunks.map((chunk, index) => ({
    id: `chunk-${index}`,
    document_id: DOC,
    project_id: "p1",
    filename: "a.txt",
    text: chunk.text,
    chunk_index: index,
    token_count: 3,
    chunking_method: method,
    chunk_size: size,
    chunk_overlap: 0,
    start_char: chunk.start,
    end_char: chunk.end,
    metadata: {},
    created_at: "2026-01-02T03:04:05Z",
  }));
}

type Preview = {
  document_id?: string;
  text?: string;
  config: Record<string, unknown> & { method: string };
};

export function visualizerServer() {
  const server = {
    documents: {
      [DOC]: documentDetail("alpha beta gamma delta"),
    } as Record<string, DocumentDetail>,
    stored: [] as ReturnType<typeof storedChunks>,
    requests: [] as string[],
    /** Bodies of the preview requests, in order. */
    previews: [] as Preview[],
    bodies: [] as unknown[],
    /** The record of `job-1`; null is not found. */
    job: null as null | { started_at: string | null; finished_at: string | null },
    /** Answers a preview; by default cuts the text into the asked size. */
    preview: null as
      | null
      | ((body: Preview, signal: AbortSignal) => Promise<Response> | Response),
    count: (line: string) =>
      server.requests.filter((request) => request === line).length,
    async fetch(request: Request): Promise<Response> {
      const url = new URL(request.url);
      const path = url.pathname.replace("/api/v1", "");
      const line = `${request.method} ${path}`;
      server.requests.push(line);
      const body = request.method === "POST" ? await request.json() : undefined;
      if (path === "/vocabulary") return json(vocabulary);
      if (line === "POST /preview/chunking") {
        server.previews.push(body as Preview);
        if (server.preview) {
          return server.preview(body as Preview, request.signal);
        }
        const { document_id, text, config } = body as Preview;
        const source =
          text ?? server.documents[document_id!].extracted_text ?? "";
        return json(previewOf(source, Number(config.chunk_size)));
      }
      if (line === "GET /documents") {
        const items = Object.values(server.documents);
        return json({ items, total: items.length, page: 1, per_page: 100 });
      }
      const chunks = path.match(/^\/documents\/([^/]+)\/chunks$/);
      if (chunks) {
        const page = Number(url.searchParams.get("page"));
        return json({
          items: server.stored.slice((page - 1) * 100, page * 100),
          total: server.stored.length,
          page,
          per_page: 100,
        });
      }
      const one = path.match(/^\/documents\/([^/]+)$/);
      if (one) {
        const found = server.documents[one[1]];
        return found
          ? json(found)
          : failure(404, "NOT_FOUND", "Document not found");
      }
      if (line === "GET /jobs") {
        return json({ items: [], total: 0, page: 1, per_page: 100 });
      }
      if (line === "POST /projects/p1/chunk") {
        server.bodies.push(body);
        return json({ job_id: "job-1" }, 202);
      }
      if (line === "GET /jobs/job-1") {
        return server.job
          ? json({ id: "job-1", ...server.job })
          : failure(404, "NOT_FOUND", "Job not found");
      }
      if (line === "POST /pipelines") {
        server.bodies.push(body);
        return json({ id: "pipe-1" }, 201);
      }
      throw new Error(`Unexpected ${line}`);
    },
  };
  return server;
}
