"use client";

import { Coins } from "lucide-react";
import { Popover } from "radix-ui";
import { useRef, useState } from "react";
import { useStore } from "zustand";

import { NumberField } from "@/components/builder/config/fields";
import { useBuilder } from "@/components/builder/context";
import { Facts } from "@/components/project/facts";
import { ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { useCloseOnHide } from "@/components/ui/overlay";
import { costChip, partRows, totalRows, type Row } from "@/lib/cost-view";
import { cn } from "@/lib/utils";

const TONES = {
  ok: "text-ok",
  warn: "text-warn",
  danger: "text-danger",
  unknown: "text-muted",
};

function Part({ title, rows }: { title: string; rows: Row[] }) {
  if (rows.length === 0) return null;
  return (
    <section aria-label={title}>
      <h3 className="text-xs font-semibold">{title}</h3>
      <Facts items={rows} />
    </section>
  );
}

/**
 * What a query costs, from the check the health badge already asks for: nothing is requested
 * here.
 */
export function CostPopover() {
  const { store } = useBuilder();
  const report = useStore(store, (s) => s.report);
  const failure = useStore(store, (s) => s.checkError);
  const queries = useStore(
    store,
    (s) => (s.settings.queries_per_month as number | undefined) ?? 1000,
  );
  const [open, setOpen] = useState(false);
  useCloseOnHide(open, () => setOpen(false));
  const content = useRef<HTMLDivElement>(null);

  const cost = report?.estimated_cost;
  const chip = cost ? costChip(cost, report.warnings) : null;
  const label =
    chip?.label ?? (failure ? "Cost not available" : "Estimating cost");

  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <Popover.Trigger asChild>
        <Button size="sm" aria-label={`Estimated cost: ${label}`}>
          <Coins
            aria-hidden
            className={cn("size-4", TONES[chip?.tone ?? "unknown"])}
          />
          {label}
        </Button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          ref={content}
          align="start"
          sideOffset={4}
          collisionPadding={8}
          aria-label="Estimated cost"
          className="z-50 flex max-h-[60dvh] w-80 max-w-[calc(100vw-1rem)] flex-col gap-2 overflow-y-auto rounded-md border border-border bg-surface p-3 text-13 shadow-overlay"
        >
          {!cost ? (
            failure ? (
              <ErrorState
                error={failure}
                onRetry={() => {
                  // The button goes away with the error.
                  content.current?.focus();
                  store.getState().checkAgain();
                }}
              />
            ) : (
              <LoadingState label="Estimating the cost" />
            )
          ) : (
            <>
              <NumberField
                label="Queries per month"
                value={queries}
                min={1}
                max={10_000_000}
                onCommit={(value) =>
                  store
                    .getState()
                    .setSettings({ queries_per_month: value ?? 1000 })
                }
              />
              {cost.status === "ok" ? (
                <>
                  <Part
                    title="One query"
                    rows={partRows(cost.per_query_breakdown)}
                  />
                  <Part
                    title="Indexing"
                    rows={
                      cost.doc_char_count > 0
                        ? partRows(cost.ingestion_breakdown)
                        : []
                    }
                  />
                  <Part title="In total" rows={totalRows(cost)} />
                </>
              ) : (
                <p>
                  {chip!.label}. The server gives no amount for this pipeline.
                </p>
              )}
              {cost.notes.map((note, at) => (
                <p key={at} className="text-xs wrap-anywhere text-muted">
                  {note}
                </p>
              ))}
              <p className="text-xs text-muted">
                Estimates in US dollars from list prices of {cost.prices_as_of}
                {cost.prices_verified ? "" : ", prices not verified"}.
              </p>
            </>
          )}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}
