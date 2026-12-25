"use client";

import { useState } from "react";

import { DefaultNote } from "@/components/builder/config/fields";
import { techniqueContext } from "@/components/builder/node-info";
import type { NodeConfigProps } from "@/components/builder/slots";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { ChunkConfigPanel } from "@/components/visualizer/chunk-config-panel";
import { LivePreview } from "@/components/visualizer/live-preview";
import type { Vocabulary } from "@/lib/api/types";
import {
  configFor,
  formFromConfig,
  paramsOf,
  validateChunkConfig,
  whole,
  type ChunkConfigForm,
  type ChunkSettings,
} from "@/lib/chunk-config";
import { withPrimary, type Config } from "@/lib/technique-ops";

/** The node's settings as `POST /preview/chunking` names them: its primary is the method. */
function formOf(config: Config, method: string, vocabulary: Vocabulary) {
  return formFromConfig(
    { ...config, method } as unknown as ChunkSettings,
    vocabulary,
  );
}

/** Try other settings on typed text; the node changes only when they are taken. */
function Trial({
  start,
  vocabulary,
  onApply,
}: {
  start: ChunkConfigForm;
  vocabulary: Vocabulary;
  onApply: (form: ChunkConfigForm) => void;
}) {
  const [form, setForm] = useState(start);
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <ChunkConfigPanel
        vocabulary={vocabulary}
        form={form}
        errors={validateChunkConfig(form, vocabulary)}
        onChange={setForm}
      />
      <LivePreview
        config={configFor(form.method, form, vocabulary)}
        onApply={() => onApply(form)}
      />
    </div>
  );
}

export function ChunkerForm({ config, onChange, vocabulary }: NodeConfigProps) {
  const context = techniqueContext(vocabulary, "chunker");
  const method =
    (config.primary as string | undefined) ?? context.defaultPrimary;
  const stored = formOf(config, method, vocabulary);
  const over = JSON.stringify(config);
  // Settings typed that cannot be saved yet, for as long as the node stays as it was.
  const [draft, setDraft] = useState<{
    over: string;
    form: ChunkConfigForm;
  } | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [trying, setTrying] = useState(false);
  const form = draft?.over === over ? draft.form : stored;
  const errors = validateChunkConfig(form, vocabulary);

  /** Takes a whole form into the node; false while it has a setting that cannot be saved. */
  const apply = (next: ChunkConfigForm): boolean => {
    if (Object.keys(validateChunkConfig(next, vocabulary)).length > 0) {
      return false;
    }
    const listed = paramsOf(vocabulary, next.method);
    const now = formOf(config, method, vocabulary);
    const patch: Config = {};
    if (next.method !== method) {
      const chosen = withPrimary(config, next.method, context);
      patch.primary = chosen.primary;
      if (chosen.techniques) patch.techniques = chosen.techniques;
    }
    for (const param of listed) {
      if (next[param] === now[param]) continue;
      patch[param] =
        param === "base_method" ? next.base_method : whole(next[param]);
    }
    const half = Math.floor(Number(next.chunk_size) / 2);
    if (!listed.includes("overlap") && Number(next.overlap) > half) {
      // The API checks the overlap even for a method that does not read it.
      patch.overlap = 0;
      setNote(
        "The overlap, which this method does not use, was set to 0 so that this size is allowed.",
      );
    } else {
      setNote(null);
    }
    onChange(patch);
    return true;
  };

  const change = (next: ChunkConfigForm) => {
    // Another method starts from what the node holds, not from what could not be saved.
    const wanted =
      next.method === form.method ? next : { ...stored, method: next.method };
    setDraft(apply(wanted) ? null : { over, form: wanted });
  };

  return (
    <div className="flex min-w-0 flex-col gap-3">
      <ChunkConfigPanel
        vocabulary={vocabulary}
        form={form}
        errors={errors}
        onChange={change}
      />
      {Object.keys(errors).length > 0 && (
        <p role="status" className="text-13 text-danger">
          Not applied until the settings above are valid.
        </p>
      )}
      {note && (
        <p role="status" className="text-13">
          {note}
        </p>
      )}
      {paramsOf(vocabulary, method).includes("chunk_size") && (
        <div className="text-xs text-muted">
          <DefaultNote
            name="chunk_size"
            value={whole(stored.chunk_size)}
            vocabulary={vocabulary}
          />
        </div>
      )}
      {paramsOf(vocabulary, method).includes("overlap") && (
        <div className="text-xs text-muted">
          <DefaultNote
            name="overlap"
            value={whole(stored.overlap)}
            vocabulary={vocabulary}
          />
        </div>
      )}
      <Button size="sm" onClick={() => setTrying(true)}>
        Try on text
      </Button>
      <Dialog
        open={trying}
        onOpenChange={setTrying}
        title="Try chunking on text"
        description="The node changes only if you choose to use the settings."
        size="lg"
      >
        <Trial
          start={stored}
          vocabulary={vocabulary}
          onApply={(next) => {
            if (apply(next)) {
              setDraft(null);
              setTrying(false);
            }
          }}
        />
      </Dialog>
    </div>
  );
}
