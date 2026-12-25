// covers: F-UI-24
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { strToU8, zipSync } from "fflate";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { UploadZone, type UploadZoneProps } from "@/components/upload/upload-zone";
import type { UploadSelection } from "@/lib/upload-selection";
import { dirEntry, fileEntry, transfer } from "@/test/fixtures/entries";
import { json } from "@/test/fixtures/auth";
import { fileTypes, limits } from "@/test/fixtures/vocabulary";
import { renderWithClient } from "@/test/render";

const submit = vi.fn<(selection: UploadSelection) => void>();

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => json({ limits, file_types: fileTypes })),
  );
});
afterEach(() => {
  submit.mockReset();
  vi.unstubAllGlobals();
});

async function zone(props: Partial<UploadZoneProps> = {}) {
  renderWithClient(
    <UploadZone onSubmit={submit} submitLabel="Upload files" {...props} />,
  );
  await screen.findByText(/Up to 1 MB per file/);
  return userEvent.setup();
}

const input = () => screen.getByLabelText<HTMLInputElement>("Files to upload");
const upload = () => screen.getByRole("button", { name: "Upload files" });
const text = (name: string, size = 3) => new File(["x".repeat(size)], name);
const drop = (entries: FileSystemEntry[]) =>
  fireEvent.drop(screen.getByTestId("upload-zone"), {
    dataTransfer: transfer(entries),
  });

describe("UploadZone", () => {
  it("states the limits from the API", async () => {
    await zone();
    expect(
      screen.getByText("Up to 1 MB per file; 4 files and 2 MB per upload."),
    ).toBeInTheDocument();
  });

  it("refuses an oversize file and sends the others", async () => {
    const actor = await zone();
    await actor.upload(input(), [
      text("a.txt"),
      text("big.txt", 1024 * 1024 + 1),
      text("b.txt"),
    ]);
    const row = screen.getByText("big.txt").closest("tr")!;
    expect(row).toHaveTextContent("Refused: Over the limit of 1 MB per file");
    expect(within(row).getByRole("checkbox")).toBeDisabled();
    expect(within(row).getByRole("checkbox")).not.toBeChecked();
    await actor.click(upload());
    const selection = submit.mock.calls[0][0];
    expect(selection.kind).toBe("batch");
    expect(
      selection.kind === "batch" && selection.files.map((f) => f.path),
    ).toEqual(["a.txt", "b.txt"]);
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("cannot send when everything is refused", async () => {
    const actor = await zone();
    await actor.upload(input(), text("old.doc"));
    expect(screen.getByText(/save as .docx/)).toBeInTheDocument();
    expect(upload()).toBeDisabled();
  });

  it("says how many refused files the list is too short to show", async () => {
    const actor = await zone();
    await actor.upload(input(), [
      ...Array.from({ length: 200 }, (_, n) => text(`${n}.txt`)),
      text("old.doc"),
      text("older.doc"),
      text("last.txt"),
    ]);
    expect(
      screen.getByText(
        /Showing the first 200 of 203\. 2 of those not shown are refused and will be left out\./,
      ),
    ).toBeInTheDocument();
  });

  it("takes the same file twice", async () => {
    const actor = await zone();
    const file = text("a.txt");
    for (let n = 1; n <= 2; n += 1) {
      await actor.upload(input(), file);
      expect(input().value).toBe("");
      await actor.click(upload());
      expect(submit).toHaveBeenCalledTimes(n);
    }
    expect(submit.mock.calls[1][0]).toEqual({ kind: "file", file });
  });

  it("leaves a deselected file out", async () => {
    const actor = await zone();
    await actor.upload(input(), [text("a.txt"), text("b.txt"), text("c.txt")]);
    await actor.click(screen.getByRole("checkbox", { name: "Include b.txt" }));
    expect(screen.getByText(/2 of 3 files selected/)).toBeInTheDocument();
    await actor.click(upload());
    const selection = submit.mock.calls[0][0];
    expect(
      selection.kind === "batch" && selection.files.map((f) => f.path),
    ).toEqual(["a.txt", "c.txt"]);
  });

  it("refuses a batch over the count as a whole", async () => {
    const actor = await zone();
    await actor.upload(
      input(),
      [1, 2, 3, 4, 5].map((n) => text(`${n}.txt`)),
    );
    expect(screen.getByRole("alert")).toHaveTextContent("at most 4 files");
    expect(upload()).toBeDisabled();
    await actor.click(screen.getByRole("checkbox", { name: "Include 5.txt" }));
    expect(upload()).toBeEnabled();
  });

  it("refuses two files where one is asked for", async () => {
    await zone({ multiple: false });
    drop([fileEntry("a.txt"), fileEntry("b.txt")]);
    expect(await screen.findByText("Choose one file")).toBeInTheDocument();
    expect(submit).not.toHaveBeenCalled();
    expect(
      screen.queryByRole("button", { name: "Choose a folder" }),
    ).not.toBeInTheDocument();
  });

  it("takes no folder where one file is asked for", async () => {
    await zone({ multiple: false });
    drop([dirEntry("docs", [fileEntry("docs/a.txt")])]);
    expect(
      await screen.findByText("Folders are not accepted here"),
    ).toBeInTheDocument();
  });

  it("marks a ZIP picked together with other files", async () => {
    const actor = await zone();
    await actor.upload(input(), [text("a.zip"), text("b.txt")]);
    expect(screen.getByText("a.zip").closest("tr")).toHaveTextContent(
      "Upload archives one at a time",
    );
    await actor.click(upload());
    expect(submit.mock.calls[0][0].kind).toBe("file");
  });

  it("lists a dropped folder with its paths and says what was left out", async () => {
    await zone();
    drop([
      dirEntry("docs", [
        fileEntry("docs/a.txt"),
        fileEntry("docs/.DS_Store"),
      ]),
    ]);
    expect(await screen.findByText("docs/a.txt")).toBeInTheDocument();
    expect(
      screen.getByText("1 hidden or system item was left out."),
    ).toBeInTheDocument();
  });

  it("says when a folder cannot be read", async () => {
    await zone();
    drop([dirEntry("locked", [], { broken: true })]);
    expect(
      await screen.findByText("Could not read locked."),
    ).toBeInTheDocument();
  });

  it("renders a file name as text", async () => {
    const actor = await zone();
    await actor.upload(input(), text("<img src=x>.txt"));
    expect(screen.getByText("<img src=x>.txt")).toBeInTheDocument();
    expect(document.querySelector("img")).toBeNull();
  });

  it("does not let a drop beside the zone open the file", async () => {
    await zone();
    const event = new Event("drop", { bubbles: true, cancelable: true });
    Object.assign(event, { dataTransfer: { types: ["Files"] } });
    document.body.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
  });

  const archive = () =>
    new File(
      [
        zipSync({
          "a.txt": strToU8("alpha"),
          "b.txt": strToU8("beta"),
        }) as Uint8Array<ArrayBuffer>,
      ],
      "docs.zip",
    );

  it("sends a whole ZIP as it is", async () => {
    const actor = await zone();
    const file = archive();
    await actor.upload(input(), file);
    await screen.findByRole("checkbox", { name: "Include a.txt" });
    await actor.click(upload());
    expect(submit).toHaveBeenCalledWith({ kind: "zip", file });
  });

  it("sends the chosen entries only when some are deselected", async () => {
    const actor = await zone();
    await actor.upload(input(), archive());
    await actor.click(
      await screen.findByRole("checkbox", { name: "Include a.txt" }),
    );
    await actor.click(upload());
    await waitFor(() => expect(submit).toHaveBeenCalled());
    const selection = submit.mock.calls[0][0];
    expect(selection.kind).toBe("batch");
    expect(
      selection.kind === "batch" && selection.files.map((f) => f.path),
    ).toEqual(["b.txt"]);
  });

  it("sends an archive it cannot list as it is", async () => {
    const actor = await zone();
    await actor.upload(input(), new File(["PK nonsense"], "bad.zip"));
    expect(
      await screen.findByText(/Could not list this archive/),
    ).toBeInTheDocument();
    await actor.click(upload());
    expect(submit.mock.calls[0][0].kind).toBe("zip");
  });
});
