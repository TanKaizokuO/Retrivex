/** Answers of the two analyze routes, and a stand-in for the upload's XMLHttpRequest. */
import type {
  CorpusAnalysis,
  CorpusFile,
  FileAnalysis,
  Recommendation,
} from "@/lib/api/types";
import { analysis as stored } from "@/test/fixtures/analysis";

export class FakeXhr {
  static all: FakeXhr[] = [];
  upload: { onprogress: ((event: ProgressEvent) => void) | null } = {
    onprogress: null,
  };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;
  status = 0;
  responseText = "";
  url = "";
  body: FormData | null = null;
  aborted = false;

  constructor() {
    FakeXhr.all.push(this);
  }
  open(_method: string, url: string) {
    this.url = url;
  }
  setRequestHeader() {}
  getResponseHeader() {
    return null;
  }
  send(body: FormData) {
    this.body = body;
  }
  abort() {
    this.aborted = true;
    this.onabort?.();
  }
  /** The names of the files sent under `field`. */
  names(field: "file" | "files") {
    return (this.body?.getAll(field) ?? []).map((file) => (file as File).name);
  }
  progress(percent: number) {
    this.upload.onprogress?.({
      lengthComputable: true,
      loaded: percent,
      total: 100,
    } as ProgressEvent);
  }
  answer(status: number, body: unknown) {
    this.status = status;
    this.responseText = JSON.stringify(body);
    this.onload?.();
  }
}

export const envelope = (message: string, details: object = {}) => ({
  error: { code: "VALIDATION_ERROR", message, request_id: "req-1", details },
});

const choices = stored().choices!;
const recommendation = stored().recommendation as Recommendation;

const figures = {
  status: "ok" as const,
  error: null,
  document_type: "legal",
  confidence_score: 0.9,
  classification: null,
  reasoning: "Short clauses.",
  recommended_config: null,
  content_signals: {},
  structure: {
    has_headings: true,
    has_tables: false,
    has_code_blocks: false,
    hierarchy_depth: 2,
    avg_paragraph_length: 42.5,
  },
  density: {
    avg_sentence_length: 18.2,
    vocabulary_richness: 0.512,
    technical_term_density: 0.031,
  },
  choices,
};

export function fileAnalysis(over: Partial<FileAnalysis> = {}): FileAnalysis {
  return {
    ...figures,
    filename: "a.txt",
    pipeline_recommendation: recommendation,
    ...over,
  };
}

export function corpusFile(
  filename: string,
  over: Partial<CorpusFile> = {},
): CorpusFile {
  return {
    ...figures,
    filename,
    pipeline_recommendation: { status: "ok", error: null, confidence: 0.7 },
    ...over,
  };
}

export function brokenFile(filename: string, error: string): CorpusFile {
  return corpusFile(filename, {
    status: "failed",
    error,
    document_type: null,
    confidence_score: null,
    reasoning: null,
    structure: null,
    density: null,
    choices: null,
    pipeline_recommendation: null,
  });
}

export function corpus(
  files: CorpusFile[] = [corpusFile("a.txt"), corpusFile("b.txt")],
  over: Partial<CorpusAnalysis> = {},
): CorpusAnalysis {
  const failed = files.filter((file) => file.status !== "ok").length;
  return {
    status: failed === 0 ? "ok" : failed < files.length ? "partial" : "failed",
    error: null,
    project_id: null,
    file_count: files.length,
    analyzed_count: files.length - failed,
    failed_count: failed,
    corpus_size: "small",
    priority: "accuracy",
    budget: "moderate",
    analyzed_at: "2026-01-02T03:04:05Z",
    corpus_fingerprint: "f1",
    document_type: "legal",
    confidence_score: 0.9,
    classification: null,
    reasoning: "Short clauses.",
    recommended_config: null,
    content_signals: {},
    structure: figures.structure,
    density: figures.density,
    pipeline_recommendation: recommendation,
    choices,
    files,
    ...over,
  };
}
