"use client";

import { Download, FileCode } from "lucide-react";
import { useEffect, useEffectEvent, useRef, useState } from "react";
import { useStore } from "zustand";

import { useBuilder } from "@/components/builder/context";
import { saveProblem, useSavePipeline } from "@/components/builder/save-button";
import { contentOf } from "@/components/builder/store";
import { ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { useReturnFocus } from "@/components/ui/overlay";
import { toast } from "@/components/ui/toast";
import { api, toApiError } from "@/lib/api/client";
import { zipName } from "@/lib/export-name";
import { useLatestRequest } from "@/lib/use-latest-request";
import { cn } from "@/lib/utils";

/** The server refused the graph itself; asking again would be refused again. */
function Refused({
  error,
  onShow,
}: {
  error: unknown;
  onShow: (node: string) => void;
}) {
  const failure = toApiError(error);
  const details = (failure.details ?? {}) as {
    reason?: string;
    node_id?: unknown;
  };
  if (details.reason !== "export_unsupported") return null;
  const node = typeof details.node_id === "string" ? details.node_id : null;
  return (
    <div role="alert" className="flex flex-col items-start gap-2">
      <p dir="auto" className="text-13 wrap-anywhere text-danger">
        {failure.message}
      </p>
      {node && (
        <Button size="sm" onClick={() => onShow(node)}>
          Show the node
        </Button>
      )}
    </div>
  );
}

const isRefusal = (error: unknown) =>
  (toApiError(error).details as { reason?: string } | null)?.reason ===
  "export_unsupported";

/** The saved pipeline's files: a list, the chosen one's text, copy and the ZIP. */
function Files({ onShow }: { onShow: (node: string) => void }) {
  const { store } = useBuilder();
  const id = useStore(store, (s) => s.pipelineId);
  const name = useStore(store, (s) => s.name);
  const request = useLatestRequest<Record<string, string>>();
  const zip = useLatestRequest<void>();
  const [chosen, setChosen] = useState<string | null>(null);

  const ask = () =>
    request.run(id, async (signal) => {
      const { data } = await api.POST(
        "/api/v1/pipelines/{pipeline_id}/export",
        { params: { path: { pipeline_id: id } }, signal },
      );
      return data!.files;
    });
  const load = useEffectEvent(ask);
  useEffect(() => load(), [id]);

  const download = () =>
    zip.run(id, async (signal) => {
      const { data } = await api.POST(
        "/api/v1/pipelines/{pipeline_id}/export.zip",
        { params: { path: { pipeline_id: id } }, signal, parseAs: "blob" },
      );
      const url = URL.createObjectURL(data as unknown as Blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = zipName(name);
      link.click();
      // Not at once: the browser may not have read it yet.
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
    });

  if (request.status === "error") {
    return isRefusal(request.error) ? (
      <Refused error={request.error} onShow={onShow} />
    ) : (
      <ErrorState error={request.error} onRetry={ask} />
    );
  }
  if (request.status !== "done") {
    return <LoadingState label="Writing the files" />;
  }
  const paths = Object.keys(request.data).sort();
  const path = chosen && paths.includes(chosen) ? chosen : paths[0];
  if (!path) return <p className="text-13">The server sent no files.</p>;
  const text = request.data[path];

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      toast.success(`Copied ${path}`);
    } catch {
      toast.error("The browser did not allow copying. Select the text instead.");
    }
  };

  return (
    <div className="flex min-w-0 flex-col gap-2">
      {/* An export holds dozens of files: the list scrolls so the text stays in view. */}
      <ul
        aria-label="Files"
        className="flex max-h-28 flex-wrap content-start gap-1 overflow-y-auto p-0.5"
      >
        {paths.map((entry) => (
          <li key={entry} className="max-w-full">
            <button
              type="button"
              aria-current={entry === path ? "true" : undefined}
              className={cn(
                "max-w-full cursor-pointer rounded-sm border px-2 py-0.5 font-mono text-xs wrap-anywhere",
                entry === path
                  ? "border-accent bg-sunken"
                  : "border-border hover:bg-sunken",
              )}
              onClick={() => setChosen(entry)}
            >
              {entry}
            </button>
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" onClick={() => void copy()}>
          Copy this file
        </Button>
        <Button
          size="sm"
          variant="primary"
          loading={zip.status === "pending"}
          onClick={() => {
            if (zip.status !== "pending") download();
          }}
        >
          <Download aria-hidden className="size-4" />
          Download ZIP
        </Button>
      </div>
      {zip.status === "error" && (
        <p role="alert" className="text-13 wrap-anywhere text-danger">
          Not downloaded. {toApiError(zip.error).message}
        </p>
      )}
      <pre
        tabIndex={0}
        aria-label={`Contents of ${path}`}
        className="max-h-[40dvh] min-w-0 overflow-auto rounded-sm bg-sunken p-2 font-mono text-xs"
      >
        {text}
      </pre>
    </div>
  );
}

/** Export reads what is saved, so changes are saved first, on the user's word. */
function Export({ onShow }: { onShow: (node: string) => void }) {
  const { store } = useBuilder();
  const dirty = useStore(store, (s) => s.dirty);
  const stale = useStore(store, (s) => s.stale);
  const other = useStore(store, (s) => s.otherVersion);
  const saveError = useStore(store, (s) => s.saveError);
  const save = useSavePipeline();

  if (!dirty && !stale) return <Files onShow={onShow} />;
  return (
    <div className="flex flex-col items-start gap-2 text-13">
      <p>
        {stale
          ? `This pipeline was changed elsewhere${
              other === undefined ? "" : ` (version ${other})`
            }. Saving replaces that version.`
          : "Export reads the saved pipeline, and there are unsaved changes."}
      </p>
      <div className="flex flex-wrap gap-2">
        {stale && (
          <Button onClick={() => store.getState().takeServer()}>
            Load the other version
          </Button>
        )}
        <Button
          variant="primary"
          loading={save.saving}
          onClick={() => {
            if (save.saving) return;
            save.mutate({ sent: contentOf(store.getState()), over: other });
          }}
        >
          {stale ? "Replace it and export" : "Save and export"}
        </Button>
      </div>
      {saveError ? (
        <p role="alert" className="wrap-anywhere text-danger">
          Not saved. {saveProblem(toApiError(saveError))}
        </p>
      ) : null}
    </div>
  );
}

export function ExportDialog() {
  const { store } = useBuilder();
  const [open, setOpen] = useState(false);
  const back = useReturnFocus();
  /** The node "Show the node" leads to: the focus goes there when the dialog closes. */
  const shown = useRef<string | null>(null);
  return (
    <>
      <Button size="sm" onClick={() => setOpen(true)}>
        <FileCode aria-hidden className="size-4" />
        Export code
      </Button>
      <Dialog
        open={open}
        onOpenChange={setOpen}
        title="Export as a Python app"
        size="lg"
        description="The system prompt and filters are written into the files as readable text. Until APP_API_KEY is set, the exported app answers only the computer it runs on."
        onOpenAutoFocus={back.onOpenAutoFocus}
        onCloseAutoFocus={(event) => {
          const id = shown.current;
          shown.current = null;
          const node = [...document.querySelectorAll(".react-flow__node")].find(
            (element) => element.getAttribute("data-id") === id,
          );
          if (!(node instanceof HTMLElement)) {
            back.onCloseAutoFocus(event);
            return;
          }
          event.preventDefault();
          node.focus();
        }}
      >
        <Export
          onShow={(node) => {
            store.getState().select(node);
            shown.current = node;
            setOpen(false);
          }}
        />
      </Dialog>
    </>
  );
}
