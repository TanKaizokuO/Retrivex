import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { strToU8, zipSync } from "fflate";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { UploadStatus } from "@/components/upload/upload-status";
import { useUpload } from "@/components/upload/use-upload";
import type { UploadSelection } from "@/lib/upload-selection";
import { json } from "@/test/fixtures/auth";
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
  body: FormData | null = null;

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
  send(body: FormData) {
    this.body = body;
  }
  /** The names of the files of this request. */
  get names() {
    return [...this.body!.values()].map((part) => (part as File).name);
  }
  fail() {
    this.onerror?.();
  }
  abort() {
    this.onabort?.();
  }
  answer(status: number, body: unknown) {
    this.status = status;
    this.responseText = JSON.stringify(body);
    this.onload?.();
  }
}

/** What the project holds when Retry asks. */
let held: {
  id?: string;
  original_filename: string;
  file_size_bytes: number;
}[] = [];
let asked = 0;

beforeEach(() => {
  FakeXhr.all = [];
  held = [];
  asked = 0;
  vi.stubGlobal("XMLHttpRequest", FakeXhr);
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => {
      asked += 1;
      return json({ id: "p1", files: held });
    }),
  );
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

function Harness({
  selection,
  onStored,
}: {
  selection: UploadSelection;
  onStored?: (ids: string[]) => void;
}) {
  const upload = useUpload("p1", onStored);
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

async function start(
  selection: UploadSelection = batch,
  onStored?: (ids: string[]) => void,
) {
  const view = renderWithClient(
    <Harness selection={selection} onStored={onStored} />,
  );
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

const pair: UploadSelection = {
  kind: "batch",
  files: [
    { file: new File(["aaa"], "a.txt"), path: "a.txt" },
    { file: new File(["bbbb"], "b.txt"), path: "b.txt" },
  ],
};
const stored = (original_filename: string, file_size_bytes: number) => ({
  original_filename,
  file_size_bytes,
});

async function retry(actor: ReturnType<typeof userEvent.setup>) {
  await actor.click(await screen.findByRole("button", { name: "Retry" }));
}

describe("an upload whose outcome is not known", () => {
  it("says so, and Retry sends only what the project does not have", async () => {
    const { actor } = await start(pair);
    act(() => FakeXhr.all[0].fail());
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "may already be stored",
    );
    // Same name and size is the same file; the same name alone is not.
    held = [stored("a.txt", 3), stored("b.txt", 99)];
    await retry(actor);
    await waitFor(() => expect(FakeXhr.all).toHaveLength(2));
    expect(FakeXhr.all[1].names).toEqual(["b.txt"]);
    act(() =>
      FakeXhr.all[1].answer(201, { documents: [{}], failed: [], skipped: [] }),
    );
    expect(await screen.findByText("1 file uploaded")).toBeInTheDocument();
    expect(
      screen.getByText(/1 file left out: the project already has it/),
    ).toBeInTheDocument();
  });

  it("sends nothing when everything is there, also after a cancel", async () => {
    const { actor } = await start(pair);
    await actor.click(screen.getByRole("button", { name: "Cancel upload" }));
    held = [stored("a.txt", 3), stored("b.txt", 4)];
    await retry(actor);
    expect(await screen.findByText("0 files uploaded")).toBeInTheDocument();
    expect(
      screen.getByText(/2 files left out: the project already has them/),
    ).toBeInTheDocument();
    expect(FakeXhr.all).toHaveLength(1);
  });

  it("takes the files that are missing out of a ZIP", async () => {
    const archive = zipSync({
      "docs/a.txt": strToU8("aaa"),
      "docs/b.txt": strToU8("bbbb"),
    });
    const { actor } = await start({
      kind: "zip",
      file: new File([new Uint8Array(archive)], "docs.zip"),
    });
    act(() => FakeXhr.all[0].fail());
    held = [stored("a.txt", 3)];
    await retry(actor);
    await waitFor(() => expect(FakeXhr.all).toHaveLength(2));
    expect(FakeXhr.all[1].url).toBe("/api/v1/projects/p1/documents/batch");
    expect(FakeXhr.all[1].names).toEqual(["b.txt"]);
  });

  it("asks nothing after an answer that says what happened", async () => {
    const { actor } = await start(pair);
    act(() =>
      FakeXhr.all[0].answer(413, {
        error: { code: "PAYLOAD_TOO_LARGE", message: "Too large" },
      }),
    );
    expect(await screen.findByRole("alert")).not.toHaveTextContent(
      "may already be stored",
    );
    held = [stored("a.txt", 3)];
    await retry(actor);
    await waitFor(() => expect(FakeXhr.all).toHaveLength(2));
    expect(FakeXhr.all[1].names).toEqual(["a.txt", "b.txt"]);
    expect(asked).toBe(0);
  });

  it("names what each try stored to its caller, also a Retry that sends less", async () => {
    const onStored = vi.fn();
    const { actor } = await start(pair, onStored);
    act(() => FakeXhr.all[0].fail());
    expect(onStored).not.toHaveBeenCalled();
    held = [stored("a.txt", 3)];
    await retry(actor);
    await waitFor(() => expect(FakeXhr.all).toHaveLength(2));
    act(() =>
      FakeXhr.all[1].answer(201, {
        documents: [{ id: "d2" }],
        failed: [],
        skipped: [],
      }),
    );
    await waitFor(() => expect(onStored).toHaveBeenCalledWith(["d2"]));
    expect(onStored).toHaveBeenCalledTimes(1);
  });

  it("names the files a Retry left out because the project has them", async () => {
    const onStored = vi.fn();
    const { actor } = await start(pair, onStored);
    act(() => FakeXhr.all[0].fail());
    held = [
      { ...stored("a.txt", 3), id: "d1" },
      { ...stored("b.txt", 4), id: "d2" },
    ];
    await retry(actor);
    await waitFor(() => expect(onStored).toHaveBeenCalledWith(["d1", "d2"]));
    expect(FakeXhr.all).toHaveLength(1);
  });
});
