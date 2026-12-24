import { describe, expect, it } from "vitest";

import { collectDrop, fromPicker, readEntries } from "@/lib/read-entries";
import { dirEntry, fileEntry, transfer } from "@/test/fixtures/entries";

describe("readEntries", () => {
  it("asks again until a directory has nothing more", async () => {
    const calls = { count: 0 };
    const children = Array.from({ length: 150 }, (_, n) =>
      fileEntry(`docs/${n}.txt`),
    );
    const read = await readEntries([dirEntry("docs", children, { calls })]);
    expect(read.files).toHaveLength(150);
    expect(read.files[149].path).toBe("docs/149.txt");
    expect(calls.count).toBe(3); // 100, 50 and the empty answer that ends it
  });

  it("leaves hidden and system files out of folders, and counts them", async () => {
    const read = await readEntries([
      dirEntry("docs", [
        fileEntry("docs/a.txt"),
        fileEntry("docs/.DS_Store"),
        dirEntry("docs/__MACOSX", [fileEntry("docs/__MACOSX/a")]),
        dirEntry("docs/node_modules", [], { broken: true }),
        dirEntry("docs/sub", [fileEntry("docs/sub/b.txt")]),
      ]),
      fileEntry(".env"), // dropped by itself, so kept
    ]);
    expect(read.files.map((f) => f.path)).toEqual([
      "docs/a.txt",
      "docs/sub/b.txt",
      ".env",
    ]);
    expect(read.skipped).toBe(3);
    expect(read.failed).toEqual([]);
  });

  it("reports a folder it cannot read and keeps the rest", async () => {
    const read = await readEntries([
      dirEntry("locked", [], { broken: true }),
      fileEntry("a.txt"),
    ]);
    expect(read.failed).toEqual(["locked"]);
    expect(read.files).toHaveLength(1);
  });
});

describe("collectDrop", () => {
  it("takes the entries at once", () => {
    const entry = fileEntry("a.txt");
    const drop = transfer([entry]) as unknown as DataTransfer;
    expect(collectDrop(drop)).toEqual({ entries: [entry], files: [] });
  });
});

describe("fromPicker", () => {
  it("keeps the folder paths and filters what is inside", () => {
    const inside = (path: string) => {
      const file = new File(["x"], path.split("/").at(-1)!);
      Object.defineProperty(file, "webkitRelativePath", { value: path });
      return file;
    };
    const read = fromPicker([
      inside("docs/a.txt"),
      inside("docs/.DS_Store"),
      inside("docs/__MACOSX/a.txt"),
      new File(["x"], ".env"),
    ]);
    expect(read.files.map((f) => f.path)).toEqual(["docs/a.txt", ".env"]);
    expect(read.skipped).toBe(2);
  });
});
