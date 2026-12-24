/** Stand-ins for the browser's `FileSystemEntry` objects. */

export function fileEntry(path: string, content = "x"): FileSystemEntry {
  const name = path.split("/").at(-1)!;
  return {
    isFile: true,
    isDirectory: false,
    name,
    fullPath: `/${path}`,
    file: (resolve: (file: File) => void) =>
      resolve(new File([content], name)),
  } as unknown as FileSystemEntry;
}

/** Lists 100 at a time, as Chrome does. `calls` counts the `readEntries` calls. */
export function dirEntry(
  path: string,
  children: FileSystemEntry[],
  { broken = false, calls = { count: 0 } } = {},
): FileSystemEntry {
  return {
    isFile: false,
    isDirectory: true,
    name: path.split("/").at(-1)!,
    fullPath: `/${path}`,
    createReader: () => {
      let given = 0;
      return {
        readEntries: (
          resolve: (entries: FileSystemEntry[]) => void,
          reject: (error: Error) => void,
        ) => {
          calls.count += 1;
          if (broken) {
            reject(new Error("unreadable"));
            return;
          }
          const piece = children.slice(given, given + 100);
          given += piece.length;
          resolve(piece);
        },
      };
    },
  } as unknown as FileSystemEntry;
}

/** What a drop event carries for these entries. */
export function transfer(entries: FileSystemEntry[]) {
  return {
    types: ["Files"],
    files: [],
    dropEffect: "none",
    items: entries.map((entry) => ({
      kind: "file",
      webkitGetAsEntry: () => entry,
      getAsFile: () => null,
    })),
  };
}
