import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { UploadStatus } from "@/components/upload/upload-status";
import { useUpload } from "@/components/upload/use-upload";
import type { UploadSelection } from "@/lib/upload-selection";
import { renderWithClient } from "@/test/render";

class FakeXhr {
  static all: FakeXhr[] = [];
  upload: { onprogress: ((event: ProgressEvent) => void) | null } = {
    onprogress: null,
  };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;
  status = 0;
  responseText = "";
  url = "";

  constructor() {
    FakeXhr.all.push(this);
  }
  open(_method: string, url: string) {
    this.url = url;
  }
  setRequestHeader() {}
  getResponseHeader() {
    return null;
  }
  send() {}
  abort() {
    this.onabort?.();
  }
  answer(status: number, body: unknown) {
    this.status = status;
    this.responseText = JSON.stringify(body);
    this.onload?.();
  }
}

beforeEach(() => {
  FakeXhr.all = [];
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
});
afterEach(() => vi.unstubAllGlobals());

const file = new File(["x"], "a.txt");
const batch: UploadSelection = {
  kind: "batch",
  files: [
    { file, path: "a.txt" },
    { file, path: "b.txt" },
  ],
};

function Harness({ selection }: { selection: UploadSelection }) {
  const upload = useUpload("p1");
  return (
    <>
      <button onClick={() => upload.start(selection)}>go</button>
      <UploadStatus
        state={upload.state}
        onCancel={upload.cancel}
        onRetry={upload.retry}
        onDismiss={upload.reset}
      />
    </>
  );
}

async function start(selection: UploadSelection = batch) {
  const view = renderWithClient(<Harness selection={selection} />);
  const actor = userEvent.setup();
  await actor.click(screen.getByRole("button", { name: "go" }));
  await waitFor(() => expect(FakeXhr.all).toHaveLength(1));
  return { ...view, actor };
}

const issue = { filename: "b.txt", reason: "empty_file", message: "File is empty" };

describe("useUpload", () => {
  it("shows progress, then each file that was refused, and refreshes the lists", async () => {
    const { client } = await start();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    const [xhr] = FakeXhr.all;
    expect(xhr.url).toBe("/api/v1/projects/p1/documents/batch");
    act(() =>
      xhr.upload.onprogress!(
        new ProgressEvent("progress", {
          lengthComputable: true,
          loaded: 40,
          total: 100,
        }),
      ),
    );
    expect(screen.getByRole("progressbar")).toHaveAttribute(
      "aria-valuenow",
      "40",
    );
    act(() => xhr.answer(201, { documents: [{}], failed: [issue], skipped: [] }));
    expect(await screen.findByText("1 file uploaded")).toBeInTheDocument();
    expect(screen.getByText("b.txt: File is empty")).toBeInTheDocument();
    expect(invalidate).toHaveBeenCalled();
  });

  it("lists the files of a request in which none was taken", async () => {
    await start();
    act(() =>
      FakeXhr.all[0].answer(422, {
        error: {
          code: "VALIDATION_ERROR",
          message: "No file could be ingested",
          request_id: "req-9",
          details: { documents: [], failed: [issue], skipped: [] },
        },
      }),
    );
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("No file could be ingested");
    expect(alert).toHaveTextContent("b.txt: File is empty");
    expect(alert).toHaveTextContent("req-9");
  });

  it("cancels, and Retry sends the same selection again", async () => {
    const { actor } = await start({ kind: "file", file });
    await actor.click(screen.getByRole("button", { name: "Cancel upload" }));
    expect(await screen.findByText(/Upload cancelled/)).toBeInTheDocument();
    await actor.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(FakeXhr.all).toHaveLength(2));
    act(() => FakeXhr.all[1].answer(201, { id: "d1" }));
    expect(await screen.findByText("1 file uploaded")).toBeInTheDocument();
    await actor.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText("1 file uploaded")).not.toBeInTheDocument();
  });
});
