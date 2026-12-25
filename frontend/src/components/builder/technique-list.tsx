"use client";

import { ChevronDown, ChevronUp, Star, X } from "lucide-react";
import { useRef, useState } from "react";

import { useBuilder } from "@/components/builder/context";
import { NODE_INFO, techniqueContext } from "@/components/builder/node-info";
import type { NodeType } from "@/components/builder/types";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/field";
import { Menu } from "@/components/ui/menu";
import {
  canDrop,
  MAX_TECHNIQUES,
  techniqueList,
  type Config,
} from "@/lib/technique-ops";
import { cn } from "@/lib/utils";

/** Keeps React Flow's drag, zoom and node keys away from a control inside a node. */
export const QUIET = "nodrag nopan nowheel nokey";

function confidenceTone(confidence: number): string {
  if (confidence >= 0.8) return "text-ok";
  return confidence >= 0.6 ? "text-warn" : "text-danger";
}

export function TechniqueList({
  nodeId,
  type,
  config,
}: {
  nodeId: string;
  type: NodeType;
  config: Config;
}) {
  const { store, vocabulary } = useBuilder();
  const [open, setOpen] = useState<string | null>(null);
  const add = useRef<HTMLButtonElement>(null);
  const context = techniqueContext(vocabulary, type);
  const { primary, rows } = techniqueList(config, context);
  const known = vocabulary.stages[NODE_INFO[type].stage as string] ?? [];
  const labelOf = (id: string) => known.find((t) => t.id === id)?.label ?? id;
  const present = new Set(rows.map((row) => row.id));
  const offered = known.filter(
    (t) => t.origin === "registry" && !present.has(t.id),
  );

  return (
    <div className={cn(QUIET, "cursor-default border-t border-border px-2 py-1")}>
      <p className="text-xs text-muted">Only the starred technique runs</p>
      <ul aria-label="Techniques">
        {rows.map((row) => {
          const label = labelOf(row.id);
          const starred = row.id === primary;
          const droppable = canDrop(config, row.id, context);
          return (
            <li key={row.id}>
              <div className="flex items-center gap-1">
                <Checkbox
                  aria-label={`Use ${label}`}
                  checked={row.enabled}
                  disabled={row.enabled && !droppable}
                  onChange={() =>
                    store
                      .getState()
                      .toggleTechnique(nodeId, row.id, context)
                  }
                />
                <button
                  type="button"
                  className="cursor-pointer rounded-sm p-1"
                  aria-pressed={starred}
                  aria-label={`Primary: ${label}`}
                  onClick={() =>
                    store
                      .getState()
                      .setPrimaryTechnique(nodeId, row.id, context)
                  }
                >
                  <Star
                    aria-hidden
                    className={cn(
                      "size-3.5",
                      starred ? "fill-current text-accent" : "text-subtle",
                    )}
                  />
                </button>
                <span className="min-w-0 flex-1 text-xs wrap-anywhere">
                  {label}
                </span>
                {row.confidence > 0 && (
                  <span
                    className={cn("text-xs", confidenceTone(row.confidence))}
                    title="Confidence"
                  >
                    {Math.round(row.confidence * 100)}%
                  </span>
                )}
                {row.reasoning && (
                  <button
                    type="button"
                    className="cursor-pointer rounded-sm p-1"
                    aria-expanded={open === row.id}
                    aria-label={`Why ${label}`}
                    onClick={() => setOpen(open === row.id ? null : row.id)}
                  >
                    {open === row.id ? (
                      <ChevronUp aria-hidden className="size-3.5" />
                    ) : (
                      <ChevronDown aria-hidden className="size-3.5" />
                    )}
                  </button>
                )}
                <button
                  type="button"
                  className="cursor-pointer rounded-sm p-1 disabled:cursor-not-allowed disabled:opacity-40"
                  aria-label={`Remove ${label}`}
                  disabled={row.enabled && !droppable}
                  onClick={() => {
                    store
                      .getState()
                      .removeTechnique(nodeId, row.id, context);
                    add.current?.focus();
                  }}
                >
                  <X aria-hidden className="size-3.5" />
                </button>
              </div>
              {open === row.id && (
                <p
                  dir="auto"
                  className="pl-6 text-xs text-muted wrap-anywhere"
                >
                  {row.reasoning}
                </p>
              )}
            </li>
          );
        })}
      </ul>
      <Menu
        // The menu is outside the node in the DOM but not for React: its keys must stay quiet.
        className={cn(QUIET, "max-h-72 w-72 overflow-y-auto")}
        align="start"
        trigger={
          <Button
            ref={add}
            size="sm"
            variant="ghost"
            disabled={rows.length >= MAX_TECHNIQUES || offered.length === 0}
          >
            Add technique
          </Button>
        }
        items={offered.map((t) => ({
          label: t.available
            ? t.label
            : `${t.label} (unavailable: ${t.reason ?? "no reason given"})`,
          disabled: !t.available,
          onSelect: () =>
            store.getState().addTechnique(nodeId, t.id, context),
        }))}
      />
    </div>
  );
}
