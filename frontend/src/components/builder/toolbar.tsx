"use client";

import { Redo2, Trash2, Undo2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useStore } from "zustand";

import { useBuilder } from "@/components/builder/context";
import type { BuilderSlots } from "@/components/builder/slots";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Input } from "@/components/ui/field";

/** The pipeline's name; a click edits it. Enter or leaving keeps it, Escape restores it. */
function Name() {
  const { store } = useBuilder();
  const name = useStore(store, (s) => s.name);
  const [draft, setDraft] = useState<string | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const restore = useRef(false);
  const cancelled = useRef(false);

  useEffect(() => {
    // Back to the name after Enter or Escape, not when the user went elsewhere.
    if (draft === null && restore.current) {
      restore.current = false;
      button.current?.focus();
    }
  }, [draft]);

  const commit = () => {
    if (!cancelled.current && draft !== null) {
      store.getState().setName(draft);
    }
    setDraft(null);
  };

  return (
    <h1 className="min-w-0 flex-1 basis-48 text-base font-semibold">
      {draft === null ? (
        <button
          ref={button}
          type="button"
          dir="auto"
          className="max-w-full cursor-text rounded-sm px-1 text-left wrap-anywhere hover:bg-sunken"
          title="Rename"
          onClick={() => {
            cancelled.current = false;
            setDraft(name);
          }}
        >
          {name}
        </button>
      ) : (
        <Input
          autoFocus
          dir="auto"
          aria-label="Pipeline name"
          className="w-full"
          maxLength={255}
          value={draft}
          onFocus={(event) => event.target.select()}
          onChange={(event) => setDraft(event.target.value)}
          onBlur={commit}
          onKeyDown={(event) => {
            if (event.key !== "Enter" && event.key !== "Escape") return;
            if (event.nativeEvent.isComposing) return;
            event.preventDefault();
            cancelled.current = event.key === "Escape";
            restore.current = true;
            commit();
          }}
        />
      )}
    </h1>
  );
}

/** `aria-disabled` alone looks like a button that is busy. */
const NOTHING_TO_DO = "aria-disabled:cursor-not-allowed aria-disabled:opacity-50";

export function Toolbar({ slots }: { slots: BuilderSlots }) {
  const { store } = useBuilder();
  const canUndo = useStore(store, (s) => s.past.length > 0);
  const canRedo = useStore(store, (s) => s.future.length > 0);
  const empty = useStore(
    store,
    (s) => s.nodes.length === 0 && s.edges.length === 0,
  );
  const dirty = useStore(store, (s) => s.dirty);
  const [clearing, setClearing] = useState(false);

  return (
    <div
      role="group"
      aria-label="Pipeline toolbar"
      className="flex flex-wrap items-center gap-2 border-b border-border bg-surface px-3 py-2"
    >
      <Name />
      <Button
        size="sm"
        // Not `disabled`: the last Undo would drop the focus it has.
        aria-disabled={!canUndo || undefined}
        className={canUndo ? undefined : NOTHING_TO_DO}
        aria-keyshortcuts="Control+Z Meta+Z"
        onClick={() => store.getState().undo()}
      >
        <Undo2 aria-hidden className="size-4" />
        Undo
      </Button>
      <Button
        size="sm"
        aria-disabled={!canRedo || undefined}
        className={canRedo ? undefined : NOTHING_TO_DO}
        aria-keyshortcuts="Control+Shift+Z Meta+Shift+Z Control+Y"
        onClick={() => store.getState().redo()}
      >
        <Redo2 aria-hidden className="size-4" />
        Redo
      </Button>
      <Button size="sm" disabled={empty} onClick={() => setClearing(true)}>
        <Trash2 aria-hidden className="size-4" />
        Clear
      </Button>
      {slots.health}
      {slots.cost}
      {slots.run}
      {slots.wizard}
      {slots.code}
      <p role="status" className="text-xs text-muted">
        {dirty ? "Unsaved changes" : "No unsaved changes"}
      </p>
      {slots.save ?? (
        <p className="basis-full text-xs text-warn">
          Saving is not available yet. Changes stay only while this page is
          open.
        </p>
      )}
      <ConfirmDialog
        open={clearing}
        onOpenChange={setClearing}
        title="Clear the canvas"
        body="Every node and connection is removed. Undo brings them back."
        confirmLabel="Clear"
        onConfirm={async () => store.getState().clear()}
      />
    </div>
  );
}
