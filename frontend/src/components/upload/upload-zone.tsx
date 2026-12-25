"use client";

import {
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type DragEvent,
} from "react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/field";
import { Table, Td, Th } from "@/components/ui/table";
import { $api } from "@/lib/api/client";
import { formatBytes } from "@/lib/format";
import { collectDrop, fromPicker, readEntries, type Dropped } from "@/lib/read-entries";
import {
  check,
  checkBatch,
  classify,
  extensionOf,
  isZip,
  type Check,
  type FileTypes,
  type UploadLimits,
  type UploadSelection,
} from "@/lib/upload-selection";
import { cn } from "@/lib/utils";
import { extractSelected, listZip } from "@/lib/zip-listing";

export interface UploadZoneProps {
  /** Given what was selected and can be sent; the zone is then empty again. */
  onSubmit: (selection: UploadSelection) => void;
  multiple?: boolean;
  folders?: boolean;
  zip?: boolean;
  /** Extensions with their dot; anything else is refused. */
  accept?: string[];
  compact?: boolean;
  disabled?: boolean;
  submitLabel: string;
}

/** Above any of these, an archive's entries are listed but cannot be deselected. */
const DESELECT_LIMITS = {
  bytes: 50 * 1024 * 1024,
  entries: 1000,
  declaredBytes: 200 * 1024 * 1024,
};
const ROWS_SHOWN = 200;

interface Archive {
  file: File;
  state: "reading" | "listed" | "fixed" | "unreadable" | "refused";
}

/** One line of the list: a picked file, or an entry of a picked archive. */
interface Row {
  path: string;
  size: number;
  checked: boolean;
  file?: File;
}

interface Picked {
  rows: Row[];
  archive?: Archive;
  skipped: number;
  failed: string[];
  notice?: string;
}

const NOTHING: Picked = { rows: [], skipped: 0, failed: [] };

interface Rules {
  limits?: UploadLimits;
  fileTypes?: FileTypes;
  zip: boolean;
  accept?: string[];
}

/** What is wrong with a picked file, given what else was picked. */
function judge(
  file: { name: string; size: number },
  alone: boolean,
  { limits, fileTypes, zip, accept }: Rules,
): Check {
  const refuse = (message: string): Check => ({ level: "error", message });
  if (accept && !accept.includes(extensionOf(file.name))) {
    return refuse(`Only ${accept.join(", ")} files are accepted here`);
  }
  if (isZip(file.name)) {
    if (!zip) return refuse("Archives are not accepted here");
    if (!alone) return refuse("Upload archives one at a time");
  }
  return check(file, limits, fileTypes);
}

function Note({ level, message }: Check) {
  if (level === "ok") return null;
  return (
    <span
      className={cn(
        "block text-xs",
        level === "error" ? "text-danger" : "text-warn",
      )}
    >
      {level === "error" ? "Refused: " : "Warning: "}
      {message}
    </span>
  );
}

/** Stops the browser from opening a file that is dropped beside the zone. */
function useKeepDrops() {
  useEffect(() => {
    const keep = (event: globalThis.DragEvent) => {
      if (event.defaultPrevented) return; // the zone's own
      if (!event.dataTransfer?.types.includes("Files")) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "none";
    };
    window.addEventListener("dragover", keep);
    window.addEventListener("drop", keep);
    return () => {
      window.removeEventListener("dragover", keep);
      window.removeEventListener("drop", keep);
    };
  }, []);
}

export function UploadZone({
  onSubmit,
  multiple = true,
  folders = true,
  zip = true,
  accept,
  compact = false,
  disabled = false,
  submitLabel,
}: UploadZoneProps) {
  const vocabulary = $api.useQuery(
    "get",
    "/api/v1/vocabulary",
    {},
    { staleTime: Infinity },
  );
  const limits = vocabulary.data?.limits;
  const rules: Rules = {
    limits,
    fileTypes: vocabulary.data?.file_types,
    zip,
    accept,
  };
  const [picked, setPicked] = useState<Picked>(NOTHING);
  const [busy, setBusy] = useState<"reading" | "preparing" | null>(null);
  const [over, setOver] = useState(false);
  const takesFolders = multiple && folders;
  const fileInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  // Which pick an answer belongs to: a newer one, or Clear, makes it stale.
  const generation = useRef(0);
  useKeepDrops();

  const clear = () => {
    generation.current += 1;
    setPicked(NOTHING);
    setBusy(null);
  };

  const listArchive = async (file: File, mine: number) => {
    let listing: Awaited<ReturnType<typeof listZip>> | null = null;
    try {
      listing = await listZip(file);
    } catch {
      // Told apart below; the server has the last word.
    }
    if (mine !== generation.current) return;
    if (!listing) {
      setPicked((now) => ({ ...now, archive: { file, state: "unreadable" } }));
      return;
    }
    const { entries, skipped } = listing;
    const fixed =
      file.size > DESELECT_LIMITS.bytes ||
      entries.length > DESELECT_LIMITS.entries ||
      entries.reduce((sum, e) => sum + e.size, 0) >
        DESELECT_LIMITS.declaredBytes;
    setPicked({
      rows: entries.map((e) => ({ path: e.name, size: e.size, checked: true })),
      archive: { file, state: fixed ? "fixed" : "listed" },
      skipped,
      failed: [],
    });
  };

  const take = ({ files, skipped, failed }: Dropped, mine: number) => {
    setBusy(null);
    const base = { rows: [], skipped, failed };
    if (!multiple && files.length > 1) {
      setPicked({ ...base, notice: "Choose one file" });
      return;
    }
    if (files.length === 1 && isZip(files[0].file.name)) {
      const { file } = files[0];
      // A refused archive is not opened.
      const refused = judge(file, true, rules).level === "error";
      setPicked({
        ...base,
        archive: { file, state: refused ? "refused" : "reading" },
      });
      if (!refused) void listArchive(file, mine);
      return;
    }
    setPicked({
      ...base,
      rows: files.map(({ file, path }) => ({
        path,
        size: file.size,
        file,
        checked: true,
      })),
      notice:
        files.length === 0 && failed.length === 0
          ? "No files to upload were found"
          : undefined,
    });
  };

  const onPick = (event: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? []);
    // So that picking the same file again is a change too.
    event.target.value = "";
    if (files.length === 0) return;
    take(fromPicker(files), ++generation.current);
  };

  const onDrag = (event: DragEvent) => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = disabled ? "none" : "copy";
    setOver(!disabled);
  };

  const onDrop = async (event: DragEvent) => {
    event.preventDefault();
    setOver(false);
    if (disabled) return;
    const { entries, files } = collectDrop(event.dataTransfer);
    if (entries.length === 0 && files.length === 0) return;
    const mine = ++generation.current;
    if (!takesFolders && entries.some((entry) => entry.isDirectory)) {
      setPicked({ ...NOTHING, notice: "Folders are not accepted here" });
      return;
    }
    setPicked(NOTHING);
    setBusy("reading");
    const read = await readEntries(entries);
    if (mine !== generation.current) return;
    const plain = fromPicker(files);
    take({ ...read, files: [...plain.files, ...read.files] }, mine);
  };

  const { archive, rows } = picked;
  const archiveCheck = archive
    ? judge(archive.file, true, rules)
    : ({ level: "ok" } as Check);
  const alone = rows.length === 1;
  const judged = rows.map((row) => {
    const name = row.path.split("/").at(-1) ?? row.path;
    // An entry of an archive is only informed about: the server takes the archive as a whole.
    const verdict = row.file
      ? judge(row.file, alone, rules)
      : check({ name, size: row.size }, limits, rules.fileTypes);
    const blocked = Boolean(row.file) && verdict.level === "error";
    return {
      ...row,
      verdict,
      blocked,
      checked: row.checked && !blocked,
    };
  });
  const chosen = judged.filter((row) => row.checked);
  // Refused rows that the list is too short to show. An archive's entries are refused by the
  // server, so they count too.
  const hiddenRefused = judged
    .slice(ROWS_SHOWN)
    .filter((row) => row.verdict.level === "error").length;
  const frozen = archive?.state === "fixed";
  const allEntries = chosen.length === rows.length;
  // A whole archive is sent as it is; parts of one, or several files, have the batch's limits.
  const asBatch = archive ? !allEntries : chosen.length > 1;
  const tooMuch = asBatch ? checkBatch(chosen, limits) : null;

  const sendable = archive
    ? archiveCheck.level !== "error" &&
      archive.state !== "reading" &&
      (archive.state !== "listed" || rows.length === 0 || chosen.length > 0)
    : chosen.length > 0;

  const submit = async () => {
    if (!sendable || tooMuch) return;
    let selection: UploadSelection | null;
    if (!archive) {
      selection = classify(
        chosen.map((row) => ({ file: row.file!, path: row.path })),
      );
    } else if (archive.state !== "listed" || allEntries) {
      selection = { kind: "zip", file: archive.file };
    } else {
      const mine = generation.current;
      setBusy("preparing");
      try {
        // Let the label be painted: inflating blocks the page.
        await new Promise((resolve) => setTimeout(resolve, 0));
        const files = await extractSelected(
          archive.file,
          chosen.map((row) => row.path),
        );
        selection = { kind: "batch", files };
      } catch {
        if (mine !== generation.current) return;
        setBusy(null);
        setPicked((now) => ({
          ...now,
          notice:
            "Could not read the chosen entries. Select all to upload the archive as it is.",
        }));
        return;
      }
      if (mine !== generation.current) return;
    }
    if (!selection) return;
    clear();
    onSubmit(selection);
  };

  const toggle = (index: number, checked: boolean) =>
    setPicked((now) => ({
      ...now,
      rows: now.rows.map((row, i) => (i === index ? { ...row, checked } : row)),
    }));
  const toggleAll = (checked: boolean) =>
    setPicked((now) => ({
      ...now,
      rows: now.rows.map((row) => ({ ...row, checked })),
    }));

  const off = disabled || busy !== null;
  const hasSelection = Boolean(archive) || rows.length > 0;

  return (
    <div className="flex min-w-0 flex-col gap-3">
      <div
        data-testid="upload-zone"
        onDragEnter={onDrag}
        onDragOver={onDrag}
        onDragLeave={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget as Node)) {
            setOver(false);
          }
        }}
        onDrop={onDrop}
        className={cn(
          "flex flex-col items-center gap-2 rounded-md border border-dashed border-border-strong text-center",
          compact ? "p-3" : "p-6",
          over && "border-accent bg-accent-soft",
        )}
      >
        <p className="text-muted">
          Drop {takesFolders ? "files or folders" : multiple ? "files" : "a file"}{" "}
          here, or
        </p>
        <div className="flex flex-wrap justify-center gap-2">
          <Button disabled={off} onClick={() => fileInput.current?.click()}>
            {multiple ? "Choose files" : "Choose a file"}
          </Button>
          {takesFolders ? (
            <Button disabled={off} onClick={() => folderInput.current?.click()}>
              Choose a folder
            </Button>
          ) : null}
        </div>
        {limits ? (
          <p className="text-xs text-muted">
            Up to {limits.max_upload_mb} MB per file
            {multiple
              ? `; ${limits.zip_max_entries.toLocaleString("en-US")} files and ${limits.zip_max_total_mb} MB per upload`
              : ""}
            .
          </p>
        ) : null}
        <input
          ref={fileInput}
          type="file"
          className="sr-only"
          tabIndex={-1}
          aria-label="Files to upload"
          multiple={multiple}
          accept={accept?.join(",")}
          disabled={off}
          onChange={onPick}
        />
        {takesFolders ? (
          <input
            ref={folderInput}
            type="file"
            className="sr-only"
            tabIndex={-1}
            aria-label="Folder to upload"
            disabled={off}
            onChange={onPick}
            {...{ webkitdirectory: "" }}
          />
        ) : null}
      </div>

      <div role="status" className="flex flex-col gap-1 text-13 empty:hidden">
        {busy === "reading" ? <p>Reading the folder</p> : null}
        {busy === "preparing" ? <p>Preparing the chosen entries</p> : null}
        {archive?.state === "reading" ? <p>Listing the archive</p> : null}
        {archive?.state === "unreadable" ? (
          <p className="text-warn">
            Could not list this archive. It will be uploaded as it is.
          </p>
        ) : null}
        {frozen ? (
          <p className="text-muted">
            Deselecting is not available for archives this large.
          </p>
        ) : null}
        {picked.notice ? <p className="text-danger">{picked.notice}</p> : null}
        {picked.failed.length > 0 ? (
          <p className="text-danger wrap-anywhere">
            Could not read {picked.failed.slice(0, 5).join(", ")}
            {picked.failed.length > 5
              ? ` and ${picked.failed.length - 5} more`
              : ""}
            .
          </p>
        ) : null}
        {picked.skipped > 0 ? (
          <p className="text-muted">
            {picked.skipped} hidden or system{" "}
            {picked.skipped === 1 ? "item was" : "items were"} left out.
          </p>
        ) : null}
      </div>

      {hasSelection ? (
        <div className="flex min-w-0 flex-col gap-2">
          {archive ? (
            <p className="wrap-anywhere">
              <span className="font-medium">{archive.file.name}</span>{" "}
              <span className="font-mono text-xs text-muted">
                {formatBytes(archive.file.size)}
              </span>
              <Note {...archiveCheck} />
            </p>
          ) : null}
          {rows.length > 0 ? (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-13 text-muted">
                  {chosen.length} of {rows.length}{" "}
                  {archive ? "entries" : "files"} selected,{" "}
                  {formatBytes(chosen.reduce((sum, row) => sum + row.size, 0))}
                </p>
                {!frozen ? (
                  <div className="flex gap-2">
                    <Button size="sm" disabled={off} onClick={() => toggleAll(true)}>
                      Select all
                    </Button>
                    <Button size="sm" disabled={off} onClick={() => toggleAll(false)}>
                      Select none
                    </Button>
                  </div>
                ) : null}
              </div>
              <Table aria-label={archive ? "Archive entries" : "Selected files"}>
                <thead>
                  <tr>
                    <Th className="w-8">
                      <span className="sr-only">Include</span>
                    </Th>
                    <Th>{archive ? "Entry" : "File"}</Th>
                    <Th numeric>Size</Th>
                  </tr>
                </thead>
                <tbody>
                  {judged.slice(0, ROWS_SHOWN).map((row, index) => (
                    <tr key={index}>
                      <Td>
                        <Checkbox
                          aria-label={`Include ${row.path}`}
                          checked={row.checked}
                          disabled={off || frozen || row.blocked}
                          onChange={(event) =>
                            toggle(index, event.target.checked)
                          }
                        />
                      </Td>
                      <Td className="min-w-40 wrap-anywhere">
                        {row.path}
                        <Note {...row.verdict} />
                      </Td>
                      <Td numeric>{formatBytes(row.size)}</Td>
                    </tr>
                  ))}
                </tbody>
              </Table>
              {rows.length > ROWS_SHOWN ? (
                <p className="text-xs text-muted">
                  Showing the first {ROWS_SHOWN} of{" "}
                  {rows.length.toLocaleString("en-US")}.
                  {hiddenRefused > 0
                    ? ` ${hiddenRefused.toLocaleString("en-US")} of those not shown ${
                        hiddenRefused === 1 ? "is" : "are"
                      } refused and will be left out.`
                    : ""}
                </p>
              ) : null}
            </>
          ) : null}
          {tooMuch ? (
            <p role="alert" className="text-13 text-danger">
              {tooMuch}. Select fewer files.
            </p>
          ) : null}
          <div className="flex flex-wrap gap-2">
            <Button
              variant="primary"
              disabled={disabled || !sendable || Boolean(tooMuch)}
              loading={busy === "preparing"}
              onClick={submit}
            >
              {submitLabel}
            </Button>
            <Button onClick={clear}>Clear</Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
