/** A fake API for the project page: what it holds, and every change it was asked for. */
import type { ChunkRunResult } from "@/lib/api/job-results";
import type {
  Document,
  Job,
  ProjectDetail,
  Vocabulary,
} from "@/lib/api/types";
import { failure, json } from "@/test/fixtures/auth";
import { fileTypes, limits } from "@/test/fixtures/vocabulary";

const technique = (
  id: string,
  stage: string,
  over: Record<string, unknown> = {},
) => ({
  id,
  label: id.charAt(0).toUpperCase() + id.slice(1),
  stage,
  origin: "registry",
  available: true,
  needs_llm: false,
  reason: null,
  description: "",
  status: "available",
  aliases: [],
  executes_as: null,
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
      technique("recursive", "chunking"),
      technique("sentence", "chunking"),
      technique("parent_child", "chunking", { origin: "recommender" }),
    ],
    embedding: [
      technique("retrivex-hash-384", "embedding"),
      technique("retrivex-hash-768", "embedding"),
      technique("voyage-3-large", "embedding", { available: false }),
    ],
    retrieval: [
      technique("semantic", "retrieval", { label: "Semantic" }),
      technique("keyword", "retrieval", { label: "Keyword" }),
      technique("hybrid", "retrieval", { label: "Hybrid" }),
      technique("mmr", "retrieval", { label: "MMR" }),
      technique("hyde", "retrieval", { label: "HyDE", needs_llm: true }),
      technique("multi_query", "retrieval", {
        label: "Multi query",
        needs_llm: true,
      }),
      technique("query_expansion", "retrieval", {
        label: "Query expansion",
        needs_llm: true,
      }),
      technique("self_query", "retrieval", {
        label: "Self query",
        available: false,
        status: "deferred",
        reason: "Not built yet",
      }),
      technique("graph_rag", "retrieval", {
        label: "Graph RAG",
        origin: "recommender",
      }),
    ],
  },
  enums: {
    priorities: ["accuracy", "speed", "cost"],
    budgets: ["free", "low", "moderate", "high", "unlimited"],
  },
  llm: { configured: false, default_model: null, models: [] },
} as unknown as Vocabulary;

const rerankMethod = (name: string, over: Record<string, unknown> = {}) => ({
  name,
  label: name,
  description: "",
  aliases: [],
  status: "available",
  available: true,
  reason: null,
  implementation: name,
  score_kind: "relevance",
  default_model: null,
  needs: null,
  models: [],
  parameters: {},
  ...over,
});

export const rerankMethods = {
  default_method: "bm25",
  methods: [
    rerankMethod("bm25", { label: "BM25" }),
    rerankMethod("lost_in_middle", {
      label: "Lost in the middle",
      score_kind: "none",
    }),
    rerankMethod("cohere", {
      label: "Cohere",
      available: false,
      status: "deferred",
      reason: "Needs an API key",
    }),
  ],
};

export function detail(over: Partial<ProjectDetail> = {}): ProjectDetail {
  return {
    id: "p1",
    name: "Contracts",
    description: null,
    status: "active",
    total_files: 1,
    total_chunks: 0,
    dominant_doc_type: "txt",
    created_at: "2026-01-02T03:04:05Z",
    updated_at: "2026-01-02T03:04:05Z",
    files: [],
    corpus_config: {},
    content_profile: null,
    analysis_result: null,
    analysis_outdated: false,
    unprocessed_files: 0,
    chunk_settings: [],
    analysis_documents_changed: false,
    ...over,
  };
}

export function chunkSettings(
  over: Partial<ProjectDetail["chunk_settings"][number]> = {},
): ProjectDetail["chunk_settings"][number] {
  return {
    method: "recursive",
    base_method: null,
    chunk_size: 512,
    overlap: 50,
    files: 1,
    chunks: 7,
    fully_recorded: true,
    ...over,
  };
}

export function documentRow(
  name: string,
  over: Partial<Document> = {},
): Document {
  return {
    id: `d-${name}`,
    project_id: "p1",
    filename: name,
    original_filename: name,
    file_type: "txt",
    file_size_bytes: 2048,
    status: "ready",
    error: null,
    is_processed: true,
    chunk_count: 0,
    page_count: null,
    sha256: null,
    metadata: {},
    created_at: "2026-01-02T03:04:05Z",
    updated_at: "2026-01-02T03:04:05Z",
    ...over,
  };
}

export function chunkResult(
  over: Partial<ChunkRunResult> = {},
): ChunkRunResult {
  return {
    status: "completed",
    total_chunks: 7,
    embedded_chunks: 7,
    embedding_model: "retrivex-hash-384",
    provider: "retrivex",
    truncated_chunks: 0,
    files: [{ filename: "a.txt", chunks: 7, status: "done" }],
    embedding: { failed: 0, failures: [] },
    ...over,
  };
}

export function job(over: Partial<Job> = {}): Job {
  return {
    id: "job-1",
    kind: "project.chunk",
    status: "running",
    progress: 10,
    message: "Chunking 1/1",
    payload: { project_id: "p1" },
    result: null,
    error: null,
    attempts: 1,
    max_attempts: 3,
    created_at: "2026-01-02T03:04:05Z",
    updated_at: "2026-01-02T03:04:05Z",
    started_at: null,
    finished_at: null,
    run_after: "2026-01-02T03:04:05Z",
    ...over,
  };
}

export class FakeEventSource {
  static all: FakeEventSource[] = [];
  static get latest() {
    return FakeEventSource.all.at(-1)!;
  }
  readyState = 1;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  private listeners = new Map<string, (event: Event) => void>();
  constructor(readonly url: string) {
    FakeEventSource.all.push(this);
  }
  addEventListener(name: string, listener: (event: Event) => void) {
    this.listeners.set(name, listener);
  }
  close() {
    this.readyState = 2;
  }
  emit(name: string, data: unknown) {
    this.listeners.get(name)?.(
      new MessageEvent(name, { data: JSON.stringify(data) }),
    );
  }
}

export function projectServer() {
  const server = {
    project: detail() as ProjectDetail | null,
    documents: [documentRow("a.txt")],
    jobs: [] as Job[],
    /** Documents per page; 0 is all on one. */
    pageSize: 0,
    /** Answers the next matching request instead. */
    refuse: {} as Record<string, () => Response | Promise<Response>>,
    requests: [] as string[],
    bodies: [] as unknown[],
    count: (line: string) =>
      server.requests.filter((request) => request === line).length,
    async fetch(request: Request): Promise<Response> {
      const url = new URL(request.url);
      const path = url.pathname.replace("/api/v1", "");
      const line = `${request.method} ${path}`;
      server.requests.push(line);
      const refusal = server.refuse[line];
      if (refusal) return refusal();
      if (request.method === "POST" || request.method === "PATCH") {
        server.bodies.push(await request.json().catch(() => null));
      }
      if (path === "/vocabulary") return json(vocabulary);
      if (path === "/rerank/methods") return json(rerankMethods);
      if (path === "/jobs") {
        const status = url.searchParams.get("status");
        const kind = url.searchParams.get("kind");
        const number = Number(url.searchParams.get("page") ?? 1);
        const size = Number(url.searchParams.get("per_page") ?? 20);
        const items = server.jobs.filter(
          (item) => item.status === status && (!kind || item.kind === kind),
        );
        return json({
          items: items.slice((number - 1) * size, number * size),
          total: items.length,
          page: number,
          per_page: size,
        });
      }
      if (path.startsWith("/jobs/")) {
        const found = server.jobs.find((item) => path.includes(item.id));
        return found
          ? json(found)
          : failure(404, "NOT_FOUND", "Job not found");
      }
      if (!server.project) {
        return failure(404, "NOT_FOUND", "Project not found");
      }
      if (line === "GET /projects/p1") {
        // Counted over every file, as the API does, not over a page.
        const unprocessed = server.documents.filter((item) =>
          ["pending", "processing"].includes(item.status),
        ).length;
        return json({ ...server.project, unprocessed_files: unprocessed });
      }
      if (line === "GET /projects/p1/documents") {
        const number = Number(url.searchParams.get("page"));
        const size = server.pageSize || server.documents.length;
        return json({
          items: server.documents.slice((number - 1) * size, number * size),
          total: server.documents.length,
          page: number,
          per_page: 100,
        });
      }
      if (line === "GET /projects/p1/chunk-status") {
        return json({
          project_id: "p1",
          embedding_model: "retrivex-hash-384",
          total_chunks: server.project.total_chunks,
          embedded_chunks: server.project.total_chunks,
          is_complete: server.project.total_chunks > 0,
        });
      }
      if (line === "PATCH /projects/p1") {
        const change = server.bodies.at(-1) as { status: string };
        server.project = { ...server.project, ...change };
        return json(server.project);
      }
      if (line === "DELETE /projects/p1") {
        server.project = null;
        return json({ message: "Project deleted" });
      }
      if (line === "POST /projects/p1/chunk") {
        return json({ job_id: "job-1" }, 202);
      }
      if (request.method === "DELETE") {
        server.documents = server.documents.filter(
          (item) => !path.endsWith(item.id),
        );
        return json({ message: "Document removed from project" });
      }
      if (path.endsWith("/reprocess")) {
        server.documents = server.documents.map((item) =>
          path.includes(item.id)
            ? { ...item, status: "pending", error: null }
            : item,
        );
        return json({ job_id: "job-2" }, 202);
      }
      throw new Error(`Unexpected ${line}`);
    },
  };
  return server;
}
