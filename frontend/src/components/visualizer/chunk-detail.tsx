"use client";

import { useEffect, useState, type ReactNode } from "react";

import { ProviderBadge } from "@/components/provider-badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/field";
import type { CodePointText } from "@/lib/chunk-layout";

/** A chunk as the page shows it, from a preview or from storage. */
export interface ShownChunk {
  id: string;
  start: number;
  end: number;
  text: string;
  /** Stored chunks have a count; a preview has none. */
  tokenCount: number | null;
  metadata: Record<string, unknown>;
}

/** Whether every chunk is where it says: the offsets are about this text and no other. */
export function chunksMatch(
  text: CodePointText,
  chunks: readonly ShownChunk[],
): boolean {
  return chunks.every((c) => text.slice(c.start, c.end) === c.text);
}

/** Shown in the context block, or (`embed_text`) a copy of the context and the text. */
const NOT_ROWS = new Set([
  "context",
  "context_source",
  "context_provider",
  "embed_text",
]);

function shown(value: unknown): string {
  if (value === null || value === undefined) return "Not available";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

function Row({ name, children }: { name: string; children: ReactNode }) {
  return (
    <div className="flex flex-wrap justify-between gap-x-3">
      <dt className="wrap-anywhere text-muted">{name}</dt>
      <dd className="font-mono wrap-anywhere tabular-nums">{children}</dd>
    </div>
  );
}

function Copy({ text }: { text: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  useEffect(() => {
    if (state === "idle") return;
    const timer = setTimeout(() => setState("idle"), 2000);
    return () => clearTimeout(timer);
  }, [state]);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setState("copied");
    } catch {
      setState("failed");
    }
  };
  return (
    <Button size="sm" onClick={copy}>
      <span aria-live="polite">
        {state === "copied"
          ? "Copied"
          : state === "failed"
            ? "Copy failed"
            : "Copy text"}
      </span>
    </Button>
  );
}

export interface ChunkDetailProps {
  chunks: readonly ShownChunk[];
  selected: number | null;
  onSelect: (index: number) => void;
}

/** The selected chunk, and a way to any chunk by its number. */
export function ChunkDetail({ chunks, selected, onSelect }: ChunkDetailProps) {
  const chunk = selected === null ? undefined : chunks[selected];
  const go = (index: number) => {
    if (index >= 0 && index < chunks.length) onSelect(index);
  };
  const metadata = chunk
    ? Object.entries(chunk.metadata).filter(([name]) => !NOT_ROWS.has(name))
    : [];
  const context = chunk?.metadata.context;
  const provider = chunk?.metadata.context_provider;
  const characters = chunk ? chunk.end - chunk.start : 0;

  return (
    <Card title="Chunk detail" className="flex flex-col">
      <div className="flex min-w-0 flex-col gap-3 text-13">
        {chunks.length > 0 ? (
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              disabled={selected === null || selected <= 0}
              onClick={() => go(selected! - 1)}
            >
              Previous
            </Button>
            <Button
              size="sm"
              disabled={selected !== null && selected >= chunks.length - 1}
              onClick={() => go(selected === null ? 0 : selected + 1)}
            >
              Next
            </Button>
            <Input
              type="number"
              min={1}
              max={chunks.length}
              aria-label={`Chunk number, 1 to ${chunks.length}`}
              placeholder="No."
              className="w-20"
              value={selected === null ? "" : selected + 1}
              onChange={(event) => go(Number(event.target.value) - 1)}
            />
          </div>
        ) : null}
        {!chunk ? (
          <p className="text-muted">
            {chunks.length > 0
              ? "Select a chunk in the text, or by its number."
              : "No chunks to show."}
          </p>
        ) : (
          <>
            <p className="font-medium">
              Chunk {selected! + 1} of {chunks.length.toLocaleString("en-US")}
            </p>
            <dl className="flex flex-col gap-1">
              <Row name="Characters">{characters.toLocaleString("en-US")}</Row>
              <Row name="Tokens">
                {chunk.tokenCount === null
                  ? `about ${Math.ceil(characters / 4).toLocaleString("en-US")}`
                  : chunk.tokenCount.toLocaleString("en-US")}
              </Row>
              <Row name="Chunk id">{chunk.id}</Row>
              <Row name="Start">{chunk.start.toLocaleString("en-US")}</Row>
              <Row name="End">{chunk.end.toLocaleString("en-US")}</Row>
            </dl>
            <div className="flex min-w-0 flex-col gap-1">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="font-medium">Text</h3>
                <Copy key={chunk.id} text={chunk.text} />
              </div>
              <pre
                tabIndex={0}
                aria-label="Chunk text"
                className="max-h-60 overflow-auto rounded-sm bg-sunken p-2 font-sans wrap-anywhere whitespace-pre-wrap"
              >
                {chunk.text}
              </pre>
            </div>
            {typeof context === "string" ? (
              <div className="flex min-w-0 flex-col gap-1">
                <h3 className="font-medium">Added context</h3>
                <p className="rounded-sm bg-accent-soft p-2 wrap-anywhere">
                  {context}
                </p>
                <dl>
                  <Row name="context_source">
                    {shown(chunk.metadata.context_source)}
                  </Row>
                  <Row name="context_provider">
                    {typeof provider === "string" ? (
                      <ProviderBadge provider={provider} />
                    ) : (
                      shown(provider)
                    )}
                  </Row>
                </dl>
              </div>
            ) : null}
            {metadata.length > 0 ? (
              <div className="flex min-w-0 flex-col gap-1">
                <h3 className="font-medium">Metadata</h3>
                <dl className="flex flex-col gap-1">
                  {metadata.map(([name, value]) => (
                    <Row key={name} name={name}>
                      {shown(value)}
                    </Row>
                  ))}
                </dl>
              </div>
            ) : null}
          </>
        )}
      </div>
    </Card>
  );
}
