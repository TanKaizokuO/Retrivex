/**
 * What is left of a selection after a try whose outcome is not known: the files the project does
 * not hold under the same name and size.
 */
import type { ApiError } from "@/lib/api/errors";
import type { UploadSelection } from "@/lib/upload-selection";
import { extractSelected, listZip } from "@/lib/zip-listing";

/** The server may have stored files: no answer, a server error, or an answer that is not JSON. */
export function outcomeUnknown(error: ApiError): boolean {
  return (
    error.status === 0 ||
    error.status >= 500 ||
    (error.status >= 200 && error.status < 300)
  );
}

export interface StoredFile {
  id?: string;
  original_filename: string;
  file_size_bytes: number;
}

/** A name as the server stores it (`sanitize_filename`). */
function storedName(name: string): string {
  const base = name
    .replace(/[\u0000-\u001f\u007f]/g, "")
    .replaceAll("\\", "/")
    .split("/")
    .at(-1)!
    .trim();
  const points = Array.from(base);
  if (points.length <= 255) return base;
  const dot = base.lastIndexOf(".");
  const extension = dot < 0 ? [] : Array.from(base.slice(dot));
  return points
    .slice(0, Math.max(255 - extension.length, 1))
    .concat(extension)
    .slice(0, 255)
    .join("");
}

const key = (name: string, size: number) => JSON.stringify([name, size]);

/**
 * Each stored file stands for one of the selection, not for every file of its name. The ids of
 * those that did are collected in `ids`.
 */
function matcher(held: readonly StoredFile[], ids: string[]) {
  const left = new Map<string, StoredFile[]>();
  for (const file of held) {
    const at = key(file.original_filename, file.file_size_bytes);
    left.set(at, [...(left.get(at) ?? []), file]);
  }
  return (name: string, size: number) => {
    const file = left.get(key(storedName(name), size))?.shift();
    if (file?.id) ids.push(file.id);
    return file !== undefined;
  };
}

export interface Rest {
  selection: UploadSelection | null;
  leftOut: number;
  /** The ids of the project's files that stand for what was left out. */
  heldIds: string[];
}

/**
 * `selection` null: nothing is left to send. A ZIP of which some entries are stored is sent as the
 * batch of the others.
 */
export async function withoutStored(
  selection: UploadSelection,
  held: readonly StoredFile[],
): Promise<Rest> {
  const heldIds: string[] = [];
  const isHeld = matcher(held, heldIds);
  if (selection.kind === "file") {
    const { name, size } = selection.file;
    return isHeld(name, size)
      ? { selection: null, leftOut: 1, heldIds }
      : { selection, leftOut: 0, heldIds };
  }
  if (selection.kind === "batch") {
    const files = selection.files.filter(
      ({ file }) => !isHeld(file.name, file.size),
    );
    return {
      selection: files.length > 0 ? { kind: "batch", files } : null,
      leftOut: selection.files.length - files.length,
      heldIds,
    };
  }
  let entries;
  try {
    ({ entries } = await listZip(selection.file));
  } catch {
    // The server says what is wrong with it.
    return { selection, leftOut: 0, heldIds };
  }
  const missing = entries.filter(({ name, size }) => !isHeld(name, size));
  const leftOut = entries.length - missing.length;
  if (leftOut === 0) return { selection, leftOut, heldIds };
  if (missing.length === 0) return { selection: null, leftOut, heldIds };
  const files = await extractSelected(
    selection.file,
    missing.map(({ name }) => name),
  );
  return { selection: { kind: "batch", files }, leftOut, heldIds };
}
