/**
 * Saves an analysed corpus as a project: creates it and uploads the analysed files once. A project
 * that received no file is removed again; when that fails too, the caller is told where it is.
 */
import { api } from "@/lib/api/client";
import { ApiError, isAbortError, toApiError } from "@/lib/api/errors";
import type {
  CorpusAnalysis,
  IngestIssue,
  IngestResult,
} from "@/lib/api/types";
import { uploadFiles } from "@/lib/api/upload";
import {
  endpointFor,
  filesOf,
  type UploadSelection,
} from "@/lib/upload-selection";

export type SaveOutcome =
  /** The project holds at least one file. `failed` lists those it does not hold. */
  | {
      kind: "saved";
      projectId: string;
      name: string;
      stored: number;
      failed: IngestIssue[];
      /** Left out on purpose by the server, such as system files in an archive. */
      skipped: IngestIssue[];
    }
  /** No file arrived, or the upload was cancelled (`error` null): the project is gone. */
  | {
      kind: "removed";
      name: string;
      error: ApiError | null;
      failed: IngestIssue[];
    }
  /** No file arrived and the empty project could not be removed. */
  | {
      kind: "kept";
      projectId: string;
      name: string;
      error: ApiError | null;
      removeError: ApiError;
      failed: IngestIssue[];
    };

export interface SaveOptions {
  signal?: AbortSignal;
  onProgress?: (percent: number) => void;
}

/** In the reader's locale. */
function day(now: Date): string {
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(
    now,
  );
}

export function projectName(now: Date): string {
  return `Analysis - ${day(now)}`;
}

export function projectDescription(
  analysis: CorpusAnalysis,
  now: Date,
): string {
  const files = analysis.file_count === 1 ? "file" : "files";
  const type = analysis.document_type
    ? `mostly ${analysis.document_type.replaceAll("_", " ")}, `
    : "";
  return `${analysis.file_count} ${files}, ${type}analysed on ${day(now)}`;
}

function issues(value: unknown): IngestIssue[] {
  return Array.isArray(value) ? (value as IngestIssue[]) : [];
}

/** Rejects with an `ApiError` when the project cannot be created; nothing is left behind then. */
export async function saveAsProject(
  selection: UploadSelection,
  analysis: CorpusAnalysis,
  now: Date,
  { signal, onProgress }: SaveOptions = {},
): Promise<SaveOutcome> {
  const name = projectName(now);
  // Not cancellable: a creation that is cut off may still happen, and nobody would know its id.
  const created = await api.POST("/api/v1/projects", {
    body: {
      name,
      description: projectDescription(analysis, now),
      template: "blank",
    },
  });
  const projectId = created.data!.id;

  const remove = async (
    error: ApiError | null,
    failed: IngestIssue[],
  ): Promise<SaveOutcome> => {
    try {
      await api.DELETE("/api/v1/projects/{project_id}", {
        params: { path: { project_id: projectId } },
      });
      return { kind: "removed", name, error, failed };
    } catch (removeError) {
      return {
        kind: "kept",
        projectId,
        name,
        error,
        removeError: toApiError(removeError),
        failed,
      };
    }
  };

  const { path, field, params } = endpointFor(selection, projectId);
  let answer: unknown;
  try {
    answer = await uploadFiles(path, field as never, filesOf(selection), {
      params: params as never,
      signal,
      onProgress,
    });
  } catch (error) {
    if (isAbortError(error)) return remove(null, []);
    const failure = toApiError(error);
    // The zip and batch routes list what happened per file in a 422's details.
    return remove(failure, issues(failure.details.failed));
  }

  if (selection.kind === "file") {
    return {
      kind: "saved",
      projectId,
      name,
      stored: 1,
      failed: [],
      skipped: [],
    };
  }
  const result = answer as Partial<IngestResult>;
  const stored = result.documents?.length ?? 0;
  const failed = issues(result.failed);
  if (stored === 0) return remove(null, failed);
  return {
    kind: "saved",
    projectId,
    name,
    stored,
    failed,
    skipped: issues(result.skipped),
  };
}
