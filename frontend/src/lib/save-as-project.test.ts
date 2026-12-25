// covers: F-UI-23
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  projectDescription,
  projectName,
  saveAsProject,
} from "@/lib/save-as-project";
import type { UploadSelection } from "@/lib/upload-selection";
import { corpus, envelope, FakeXhr } from "@/test/fixtures/analyze";
import { json } from "@/test/fixtures/auth";

const sent: { method: string; path: string; body?: unknown }[] = [];
let createStatus = 201;
let deleteStatus = 200;

beforeEach(() => {
  sent.length = 0;
  createStatus = 201;
  deleteStatus = 200;
  FakeXhr.all = [];
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      const path = new URL(request.url).pathname;
      sent.push({
        method: request.method,
        path,
        body: request.method === "POST" ? await request.json() : undefined,
      });
      if (request.method === "DELETE") {
        return json(
          deleteStatus === 200 ? { message: "ok" } : envelope("Not now"),
          deleteStatus,
        );
      }
      return json(
        createStatus === 201 ? { id: "p1" } : envelope("No more projects"),
        createStatus,
      );
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

const now = new Date("2026-03-04T12:00:00Z");
const file = new File(["x"], "a.txt");
const batch: UploadSelection = {
  kind: "batch",
  files: [
    { file, path: "a.txt" },
    { file: new File(["y"], "b.txt"), path: "b.txt" },
  ],
};
const issue = { filename: "b.txt", reason: "empty_file", message: "Empty" };

async function upload() {
  await vi.waitFor(() => expect(FakeXhr.all).toHaveLength(1));
  return FakeXhr.all[0];
}

describe("saveAsProject", () => {
  it("creates one project, named and described, and uploads once", async () => {
    const saving = saveAsProject(batch, corpus(), now);
    const xhr = await upload();
    expect(xhr.url).toBe("/api/v1/projects/p1/documents/batch");
    expect(xhr.names("files")).toEqual(["a.txt", "b.txt"]);
    xhr.answer(201, { documents: [{}, {}], failed: [], skipped: [] });
    await expect(saving).resolves.toMatchObject({
      kind: "saved",
      projectId: "p1",
      stored: 2,
      failed: [],
    });
    expect(sent).toHaveLength(1);
    expect(sent[0].body).toEqual({
      name: projectName(now),
      description: projectDescription(corpus(), now),
      template: "blank",
    });
    expect(projectName(now)).toMatch(/^Analysis - .*2026/);
    expect(projectDescription(corpus(), now)).toMatch(
      /^2 files, mostly legal, analysed on /,
    );
  });

  it("sends a ZIP to the ZIP route", async () => {
    const zip = new File(["z"], "a.zip");
    const saving = saveAsProject({ kind: "zip", file: zip }, corpus(), now);
    const xhr = await upload();
    expect(xhr.url).toBe("/api/v1/projects/p1/documents/zip");
    expect(xhr.names("file")).toEqual(["a.zip"]);
    xhr.answer(201, { documents: [{}], failed: [], skipped: [issue] });
    await expect(saving).resolves.toMatchObject({
      kind: "saved",
      skipped: [issue],
    });
  });

  it("keeps the project and lists the files when only some failed", async () => {
    const saving = saveAsProject(batch, corpus(), now);
    (await upload()).answer(201, {
      documents: [{}],
      failed: [issue],
      skipped: [],
    });
    await expect(saving).resolves.toMatchObject({
      kind: "saved",
      stored: 1,
      failed: [issue],
    });
    expect(sent.map((r) => r.method)).toEqual(["POST"]);
  });

  it("removes the project when every upload failed", async () => {
    const saving = saveAsProject(batch, corpus(), now);
    (await upload()).answer(
      422,
      envelope("No file could be ingested", { failed: [issue] }),
    );
    await expect(saving).resolves.toMatchObject({
      kind: "removed",
      failed: [issue],
    });
    expect(sent[1]).toMatchObject({
      method: "DELETE",
      path: "/api/v1/projects/p1",
    });
  });

  it("says where the empty project is when it cannot be removed", async () => {
    deleteStatus = 500;
    const saving = saveAsProject(batch, corpus(), now);
    (await upload()).onerror!();
    await expect(saving).resolves.toMatchObject({
      kind: "kept",
      projectId: "p1",
      removeError: { message: "Not now" },
    });
  });

  it("removes the project when the upload is cancelled", async () => {
    const controller = new AbortController();
    const saving = saveAsProject(batch, corpus(), now, {
      signal: controller.signal,
    });
    const xhr = await upload();
    controller.abort();
    await expect(saving).resolves.toMatchObject({
      kind: "removed",
      error: null,
    });
    expect(xhr.aborted).toBe(true);
    expect(sent.map((r) => r.method)).toEqual(["POST", "DELETE"]);
  });

  it("uploads nothing when the project cannot be created", async () => {
    createStatus = 409;
    await expect(saveAsProject(batch, corpus(), now)).rejects.toMatchObject({
      message: "No more projects",
    });
    expect(FakeXhr.all).toHaveLength(0);
  });
});
