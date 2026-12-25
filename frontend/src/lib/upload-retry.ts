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
  original_filename: string;
  file_size_bytes: number;
}

/** A name as the server stores it (`sanitize_filename`). */
function storedName(name: string): string {
  const base = name
    // eslint-disable-next-line no-control-regex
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

/** Each stored file stands for one of the selection, not for every file of its name. */
function matcher(held: readonly StoredFile[]) {
  const left = new Map<string, number>();
  for (const file of held) {
    const id = key(file.original_filename, file.file_size_bytes);
    left.set(id, (left.get(id) ?? 0) + 1);
  }
  return (name: string, size: number) => {
    const id = key(storedName(name), size);
    const count = left.get(id) ?? 0;
    if (count > 0) left.set(id, count - 1);
    return count > 0;
  };
}

/**
 * `selection` null: nothing is left to send. A ZIP of which some entries are stored is sent as the
 * batch of the others.
 */
export async function withoutStored(
  selection: UploadSelection,
  held: readonly StoredFile[],
): Promise<{ selection: UploadSelection | null; leftOut: number }> {
  const isHeld = matcher(held);
  if (selection.kind === "file") {
    const { name, size } = selection.file;
    return isHeld(name, size)
      ? { selection: null, leftOut: 1 }
      : { selection, leftOut: 0 };
  }
  if (selection.kind === "batch") {
    const files = selection.files.filter(
      ({ file }) => !isHeld(file.name, file.size),
    );
    return {
      selection: files.length > 0 ? { kind: "batch", files } : null,
      leftOut: selection.files.length - files.length,
    };
  }
  let entries;
  try {
    ({ entries } = await listZip(selection.file));
  } catch {
    return { selection, leftOut: 0 }; // the server says what is wrong with it
  }
  const missing = entries.filter(({ name, size }) => !isHeld(name, size));
  const leftOut = entries.length - missing.length;
  if (leftOut === 0) return { selection, leftOut };
  if (missing.length === 0) return { selection: null, leftOut };
  const files = await extractSelected(
    selection.file,
    missing.map(({ name }) => name),
  );
  return { selection: { kind: "batch", files }, leftOut };
}
