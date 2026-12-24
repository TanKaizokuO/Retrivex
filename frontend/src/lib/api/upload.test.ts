import {
  afterEach,
  beforeEach,
  describe,
  expect,
  expectTypeOf,
  it,
  vi,
} from "vitest";

import { ApiError } from "./errors";
import type { Document, IngestResult } from "./types";
import { uploadFiles, type UploadResult } from "./upload";

class FakeXhr {
  static last: FakeXhr;
  upload: { onprogress: ((event: ProgressEvent) => void) | null } = {
    onprogress: null,
  };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;
  status = 0;
  responseText = "";
  method = "";
  url = "";
  sent: FormData | null = null;
  headers: Record<string, string> = {};
  responseHeaders: Record<string, string> = {};

  constructor() {
    FakeXhr.last = this;
  }
  open(method: string, url: string) {
    this.method = method;
    this.url = url;
  }
  setRequestHeader(name: string, value: string) {
    this.headers[name] = value;
  }
  getResponseHeader(name: string) {
    return this.responseHeaders[name] ?? null;
  }
  send(body: FormData) {
    this.sent = body;
  }
  abort() {
    this.onabort?.();
  }
  answer(status: number, body: string) {
    this.status = status;
    this.responseText = body;
    this.onload?.();
  }
}

const file = new File(["text"], "a.txt", { type: "text/plain" });

beforeEach(() => vi.stubGlobal("XMLHttpRequest", FakeXhr));
afterEach(() => vi.unstubAllGlobals());

describe("uploadFiles", () => {
  it("posts the files and fields and reports progress", async () => {
    const onProgress = vi.fn();
    const pending = uploadFiles(
      "/api/v1/projects/{project_id}/documents/batch",
      "files",
      [file, file],
      { params: { path: { project_id: "p 1" } }, onProgress },
    );
    const xhr = FakeXhr.last;
    expect(xhr.method).toBe("POST");
    expect(xhr.url).toBe("/api/v1/projects/p%201/documents/batch");
    expect(xhr.sent!.getAll("files")).toHaveLength(2);
    expect(xhr.headers["content-type"]).toBeUndefined();
    xhr.upload.onprogress!(
      new ProgressEvent("progress", {
        lengthComputable: true,
        loaded: 25,
        total: 100,
      }),
    );
    expect(onProgress).toHaveBeenCalledWith(25);
    xhr.answer(201, '{"ok":true}');
    await expect(pending).resolves.toEqual({ ok: true });
  });

  it("adds query parameters and form fields", () => {
    void uploadFiles("/api/v1/datasets/import", "file", [file], {
      fields: { name: "golden", description: null },
    });
    expect(FakeXhr.last.sent!.get("name")).toBe("golden");
    expect(FakeXhr.last.sent!.has("description")).toBe(false);
    void uploadFiles("/api/v1/documents", "file", [file], {
      params: { query: { project_id: "p1" } },
    });
    expect(FakeXhr.last.url).toBe("/api/v1/documents?project_id=p1");
  });

  it("types the answer from the contract", () => {
    expectTypeOf<
      UploadResult<"/api/v1/documents">
    >().toEqualTypeOf<Document>();
    expectTypeOf<
      UploadResult<"/api/v1/documents/batch">
    >().toEqualTypeOf<IngestResult>();
  });

  it("throws the same ApiError as the client", async () => {
    const pending = uploadFiles("/api/v1/documents", "file", [file]);
    FakeXhr.last.responseHeaders = { "retry-after": "5" };
    FakeXhr.last.answer(
      413,
      '{"error":{"code":"BAD_REQUEST","message":"Too large","request_id":"r"}}',
    );
    const error = await pending.catch((reason: unknown) => reason);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      status: 413,
      code: "BAD_REQUEST",
      message: "Too large",
      requestId: "r",
      retryAfter: 5,
    });
  });

  it("does not take an unreadable 2xx as success", async () => {
    const pending = uploadFiles("/api/v1/documents", "file", [file]);
    FakeXhr.last.answer(200, "<html>");
    await expect(pending).rejects.toMatchObject({ code: "UNKNOWN" });
  });

  it("reports a failed connection as NETWORK", async () => {
    const pending = uploadFiles("/api/v1/documents", "file", [file]);
    FakeXhr.last.onerror!();
    await expect(pending).rejects.toMatchObject({ code: "NETWORK", status: 0 });
  });

  it("aborts with the signal, also one already aborted", async () => {
    const controller = new AbortController();
    const pending = uploadFiles("/api/v1/documents", "file", [file], {
      signal: controller.signal,
    });
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    await expect(
      uploadFiles("/api/v1/documents", "file", [file], {
        signal: controller.signal,
      }),
    ).rejects.toMatchObject({ name: "AbortError" });
  });
});
