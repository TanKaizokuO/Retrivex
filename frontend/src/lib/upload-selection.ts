/**
 * What a user picked for upload: which route takes it, and what can be told about each file
 * before it is sent. Pure; the limits and known types are the API's (`GET /vocabulary`).
 */
import type { Vocabulary } from "@/lib/api/types";
import type { UploadPath } from "@/lib/api/upload";

/** A file and where it came from: its path in a dropped folder or an archive, else its name. */
export interface PickedFile {
  file: File;
  path: string;
}

export type UploadSelection =
  | { kind: "file"; file: File }
  | { kind: "zip"; file: File }
  | { kind: "batch"; files: PickedFile[] };

export type UploadLimits = Vocabulary["limits"];
export type FileTypes = Vocabulary["file_types"];

export interface Check {
  level: "ok" | "warning" | "error";
  message?: string;
}

const MB = 1024 * 1024;
const IGNORED_FOLDERS = new Set([
  "__MACOSX",
  ".git",
  "node_modules",
  "__pycache__",
]);

/** Lower-cased, with its dot; a dotfile such as `.env` is all extension. As the server has it. */
export function extensionOf(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot < 0 || dot === name.length - 1 ? "" : name.slice(dot).toLowerCase();
}

export function isZip(name: string): boolean {
  return extensionOf(name) === ".zip";
}

/** A system or hidden file, by the rules the server has for archive members. */
export function isIgnored(path: string): boolean {
  const segments = path.split("/").filter(Boolean);
  const base = segments.at(-1) ?? "";
  return (
    segments.slice(0, -1).some((s) => IGNORED_FOLDERS.has(s)) ||
    base.startsWith(".") ||
    base === "Thumbs.db" ||
    base.endsWith(".pyc")
  );
}

/** One ZIP is expanded by the server, one other file is stored, everything else is a batch. */
export function classify(files: PickedFile[]): UploadSelection | null {
  if (files.length === 0) return null;
  if (files.length > 1) return { kind: "batch", files };
  const { file } = files[0];
  return { kind: isZip(file.name) ? "zip" : "file", file };
}

/** One file. Says nothing while the limits are not known. */
export function check(
  file: { name: string; size: number },
  limits: UploadLimits | undefined,
  fileTypes: FileTypes | undefined,
): Check {
  if (!limits || !fileTypes) return { level: "ok" };
  const extension = extensionOf(file.name);
  if (extension === ".doc") {
    return {
      level: "error",
      message: "Legacy .doc is not supported; save as .docx",
    };
  }
  if (file.size > limits.max_upload_mb * MB) {
    return {
      level: "error",
      message: `Over the limit of ${limits.max_upload_mb} MB per file`,
    };
  }
  if (!Object.hasOwn(fileTypes, extension)) {
    return {
      level: "warning",
      message:
        "Unknown type. It will be stored but may contain no readable text",
    };
  }
  return { level: "ok" };
}

/** Why several files cannot be sent in one request, or null. */
export function checkBatch(
  files: readonly { size: number }[],
  limits: UploadLimits | undefined,
): string | null {
  if (!limits) return null;
  if (files.length > limits.zip_max_entries) {
    return `One upload holds at most ${limits.zip_max_entries.toLocaleString("en-US")} files`;
  }
  const total = files.reduce((sum, file) => sum + file.size, 0);
  if (total > limits.zip_max_total_mb * MB) {
    return `One upload holds at most ${limits.zip_max_total_mb} MB in total`;
  }
  return null;
}

/** The route and form field for a selection, under a project when there is one. */
export function endpointFor(
  selection: UploadSelection,
  projectId: string | null,
): {
  path: UploadPath;
  field: "file" | "files";
  params?: { path: { project_id: string } };
} {
  const tail =
    selection.kind === "file" ? "" : selection.kind === "zip" ? "/zip" : "/batch";
  const root = projectId ? "/api/v1/projects/{project_id}" : "/api/v1";
  return {
    path: `${root}/documents${tail}` as UploadPath,
    field: selection.kind === "batch" ? "files" : "file",
    ...(projectId ? { params: { path: { project_id: projectId } } } : {}),
  };
}

export function filesOf(selection: UploadSelection): File[] {
  return selection.kind === "batch"
    ? selection.files.map(({ file }) => file)
    : [selection.file];
}
