import { describe, expect, it } from "vitest";

import {
  check,
  checkBatch,
  classify,
  endpointFor,
  extensionOf,
  isIgnored,
} from "@/lib/upload-selection";
import { fileTypes, limits } from "@/test/fixtures/vocabulary";

const MB = 1024 * 1024;
const picked = (...names: string[]) =>
  names.map((name) => ({ file: new File(["x"], name), path: name }));

describe("classify", () => {
  it("sends one ZIP, one file or a batch", () => {
    expect(classify([])).toBeNull();
    expect(classify(picked("a.ZIP"))?.kind).toBe("zip");
    expect(classify(picked("a.txt"))?.kind).toBe("file");
    expect(classify(picked("a.txt", "b.txt"))?.kind).toBe("batch");
  });
});

describe("check", () => {
  const of = (name: string, size = 10) =>
    check({ name, size }, limits, fileTypes);

  it("refuses an oversize file with the limit, and legacy .doc", () => {
    expect(of("a.txt", MB).level).toBe("ok");
    expect(of("a.txt", MB + 1)).toEqual({
      level: "error",
      message: "Over the limit of 1 MB per file",
    });
    expect(of("a.DOC").message).toBe(
      "Legacy .doc is not supported; save as .docx",
    );
  });

  it("warns about an unknown type and leaves it to the server", () => {
    expect(of("a.xyz").level).toBe("warning");
    expect(of("Makefile").level).toBe("warning");
    expect(of("constructor").level).toBe("warning");
    expect(of(".env").level).toBe("ok");
    expect(extensionOf("a.tar.GZ")).toBe(".gz");
    expect(extensionOf("a.")).toBe("");
  });

  it("says nothing before the limits are known", () => {
    expect(check({ name: "a.doc", size: 1e12 }, undefined, undefined)).toEqual({
      level: "ok",
    });
    expect(checkBatch([{ size: 1e12 }], undefined)).toBeNull();
  });

  it("refuses a batch as a whole over the count or the total", () => {
    expect(checkBatch(Array(4).fill({ size: 1 }), limits)).toBeNull();
    expect(checkBatch(Array(5).fill({ size: 1 }), limits)).toContain(
      "at most 4 files",
    );
    expect(checkBatch([{ size: MB }, { size: MB + 1 }], limits)).toContain(
      "2 MB",
    );
  });
});

describe("endpointFor", () => {
  const [a, b] = picked("a.txt", "b.txt");

  it("names the route and field, under the project when there is one", () => {
    expect(endpointFor({ kind: "file", file: a.file }, null)).toEqual({
      path: "/api/v1/documents",
      field: "file",
    });
    expect(endpointFor({ kind: "zip", file: a.file }, "p1")).toEqual({
      path: "/api/v1/projects/{project_id}/documents/zip",
      field: "file",
      params: { path: { project_id: "p1" } },
    });
    expect(endpointFor({ kind: "batch", files: [a, b] }, null)).toEqual({
      path: "/api/v1/documents/batch",
      field: "files",
    });
  });
});

describe("isIgnored", () => {
  it("matches hidden and system files and folders", () => {
    for (const path of [
      ".DS_Store",
      "a/.env",
      "Thumbs.db",
      "__MACOSX/a.txt",
      "a/node_modules/b.js",
      ".git/config",
      "x.pyc",
    ]) {
      expect(isIgnored(path), path).toBe(true);
    }
    expect(isIgnored("docs/a.txt")).toBe(false);
    expect(isIgnored(".github/ci.yml")).toBe(false);
  });
});
