/** Files and folders dropped on the page, read through the browser's entry API. */
import { isIgnored, type PickedFile } from "@/lib/upload-selection";

export interface Dropped {
  files: PickedFile[];
  /** Hidden and system files and folders that were left out. */
  skipped: number;
  /** Paths that could not be read. */
  failed: string[];
}

/**
 * Call inside the drop handler, before anything is awaited: the list of items is empty after
 * that. A browser without the entry API gives plain files (and no folders).
 */
export function collectDrop(transfer: DataTransfer): {
  entries: FileSystemEntry[];
  files: File[];
} {
  const entries: FileSystemEntry[] = [];
  const files: File[] = [];
  const items = Array.from(transfer.items ?? []);
  for (const item of items) {
    if (item.kind !== "file") continue;
    const entry = item.webkitGetAsEntry?.();
    if (entry) entries.push(entry);
    else {
      const file = item.getAsFile();
      if (file) files.push(file);
    }
  }
  if (items.length === 0) files.push(...Array.from(transfer.files ?? []));
  return { entries, files };
}

const fileOf = (entry: FileSystemFileEntry) =>
  new Promise<File>((resolve, reject) => entry.file(resolve, reject));

/** A directory is listed in pieces (of 100 in Chrome): ask until a piece is empty. */
async function childrenOf(
  entry: FileSystemDirectoryEntry,
): Promise<FileSystemEntry[]> {
  const reader = entry.createReader();
  const all: FileSystemEntry[] = [];
  for (;;) {
    const piece = await new Promise<FileSystemEntry[]>((resolve, reject) =>
      reader.readEntries(resolve, reject),
    );
    if (piece.length === 0) return all;
    all.push(...piece);
  }
}

/** Every file in and under the entries. Ignored folders are counted and not opened. */
export async function readEntries(
  entries: readonly FileSystemEntry[],
): Promise<Dropped> {
  const dropped: Dropped = { files: [], skipped: 0, failed: [] };

  const walk = async (entry: FileSystemEntry, depth: number) => {
    const path = entry.fullPath.replace(/^\//, "") || entry.name;
    // What the user dropped is kept whatever its name; what comes with a folder is filtered.
    // A folder is tried with a made-up child, so that it is judged as a folder.
    if (depth > 0 && isIgnored(entry.isDirectory ? `${entry.name}/x` : entry.name)) {
      dropped.skipped += 1;
      return;
    }
    try {
      if (entry.isDirectory) {
        const children = await childrenOf(entry as FileSystemDirectoryEntry);
        for (const child of children) await walk(child, depth + 1);
      } else {
        dropped.files.push({
          file: await fileOf(entry as FileSystemFileEntry),
          path,
        });
      }
    } catch {
      dropped.failed.push(path);
    }
  };

  for (const entry of entries) await walk(entry, 0);
  return dropped;
}

/** The files of a picker. With a folder picker each has its path, and is filtered like a drop. */
export function fromPicker(files: readonly File[]): Dropped {
  const dropped: Dropped = { files: [], skipped: 0, failed: [] };
  for (const file of files) {
    const path = file.webkitRelativePath || file.name;
    const inside = path.split("/").slice(1).join("/");
    if (inside && isIgnored(inside)) dropped.skipped += 1;
    else dropped.files.push({ file, path });
  }
  return dropped;
}
