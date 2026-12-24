/** What is in a ZIP, read in the browser so that entries can be left out before an upload. */
import { unzipSync } from "fflate";

import { isIgnored, isZip, type PickedFile } from "@/lib/upload-selection";

export interface ZipEntry {
  name: string;
  /** The size the archive declares. */
  size: number;
}

export interface ZipListing {
  entries: ZipEntry[];
  /** Entries the server would not take either: hidden, system, unsafe and nested archives. */
  skipped: number;
}

const bytesOf = async (file: File) => new Uint8Array(await file.arrayBuffer());

function isLeftOut(name: string): boolean {
  const path = name.replaceAll("\\", "/");
  return (
    path.startsWith("/") ||
    path.split("/").includes("..") ||
    isIgnored(path) ||
    isZip(path)
  );
}

/** Reads the list of entries only: nothing is inflated. Throws for an unreadable archive. */
export async function listZip(file: File): Promise<ZipListing> {
  const found = new Map<string, number>();
  let skipped = 0;
  unzipSync(await bytesOf(file), {
    filter: ({ name, originalSize }) => {
      if (name.endsWith("/")) return false;
      if (isLeftOut(name)) skipped += 1;
      else found.set(name, originalSize);
      return false;
    },
  });
  const entries = [...found].map(([name, size]) => ({ name, size }));
  return { entries, skipped };
}

/** Inflates the named entries only, as files under their base names. */
export async function extractSelected(
  file: File,
  names: readonly string[],
): Promise<PickedFile[]> {
  const wanted = new Set(names);
  const data = unzipSync(await bytesOf(file), {
    filter: ({ name }) => wanted.has(name),
  });
  return names.map((path) => {
    const content = data[path];
    if (!content) throw new Error(`${path} is not in the archive`);
    const base = path.replaceAll("\\", "/").split("/").at(-1) ?? path;
    return { file: new File([content as Uint8Array<ArrayBuffer>], base), path };
  });
}
