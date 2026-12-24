"use client";

import { useSearchParams } from "next/navigation";
import { useEffect, useLayoutEffect, useRef, useState } from "react";

import { CompareTable } from "@/components/guide/compare-table";
import { FilterBar } from "@/components/guide/filters";
import { StrategyCard } from "@/components/guide/strategy-card";
import { StrategyDrawer } from "@/components/guide/strategy-drawer";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Tabs } from "@/components/ui/tabs";
import { $api } from "@/lib/api/client";
import type { Strategy } from "@/lib/api/types";
import {
  CATEGORIES,
  CATEGORY_LABELS,
  filterStrategies,
  MAX_COMPARE,
  NO_FILTERS,
  parseCategory,
  sameStrategy,
  toggleCompare,
  type StrategyCategory,
  type StrategyRef,
} from "@/lib/guide";

export const COMPARE_FULL =
  "You can compare up to 3 strategies. Remove one to add another.";

/*
 * The open tab and drawer are the URL. Opening or switching the drawer adds a history entry, so
 * Back works; each entry notes how many steps back the guide was without a drawer (0 when the
 * page was entered with one open, by a shared link).
 */

function stepsBack(): number {
  const state = window.history.state as { guideSteps?: unknown } | null;
  return typeof state?.guideSteps === "number" ? state.guideSteps : 0;
}

function showStrategy({ category, id }: StrategyRef): void {
  const url = `/guide?${new URLSearchParams({ category, strategy: id })}`;
  if (url === window.location.pathname + window.location.search) return;
  const open = new URLSearchParams(window.location.search).has("strategy");
  const before = stepsBack();
  const guideSteps = !open ? 1 : before && before + 1;
  window.history.pushState({ guideSteps }, "", url);
}

function showTab(category: string): void {
  window.history.replaceState({}, "", `/guide?category=${category}`);
}

export function GuideView() {
  const params = useSearchParams();
  const category = parseCategory(params.get("category"));
  const id = params.get("strategy");
  // Without a category an id does not name a strategy.
  const open = category && id ? { category, id } : null;
  // The tab behind the drawer stays put while the drawer moves to another category.
  const urlTab = category ?? "chunking";
  const [kept, setKept] = useState<StrategyCategory>(urlTab);
  if (!open && kept !== urlTab) setKept(urlTab);
  const tab = open ? kept : urlTab;

  const list = $api.useQuery("get", "/api/v1/guide/strategies");
  const [filters, setFilters] = useState(NO_FILTERS);
  const [comparing, setComparing] = useState(false);
  const [chosen, setChosen] = useState<StrategyRef[]>([]);
  const [refused, setRefused] = useState(false);
  const compareButton = useRef<HTMLButtonElement>(null);
  const comparison = useRef<HTMLElement>(null);
  // A hidden page keeps its state: the refusal is not for the next visit.
  useLayoutEffect(() => () => setRefused(false), []);

  // Going back takes a moment; a second Escape must not go back twice.
  const closing = useRef(false);
  useEffect(() => {
    closing.current = false;
  }, [params]);
  const close = () => {
    // Also called when the page is left, which must not be undone.
    if (window.location.pathname !== "/guide" || closing.current) return;
    const steps = stepsBack();
    if (!steps) return showTab(tab);
    closing.current = true;
    window.history.go(-steps);
  };

  const toggle = (ref: StrategyRef) => {
    const next = toggleCompare(chosen, ref);
    setChosen(next.refs);
    setRefused(next.refused);
  };
  const toggleMode = () => {
    setComparing(!comparing);
    setChosen([]);
    setRefused(false);
  };

  const all = list.data?.items ?? [];
  const shown = filterStrategies(all, filters);
  const selected = chosen
    .map((ref) => all.find((s) => sameStrategy(s, ref)))
    .filter((s): s is Strategy => s !== undefined);
  const inTab = shown.filter((s) => s.category === tab);

  return (
    <>
      {list.data ? (
        <>
          <FilterBar filters={filters} onChange={setFilters} />
          <div
            className={
              comparing
                ? "sticky top-0 z-10 flex flex-col gap-2 border-b border-border bg-bg py-2"
                : "flex flex-col gap-2 pb-2"
            }
          >
            <div className="flex flex-wrap items-center gap-2">
              <Button ref={compareButton} onClick={toggleMode}>
                {comparing ? "Stop comparing" : "Compare strategies"}
              </Button>
              {comparing && (
                <span className="text-13 text-muted">
                  {selected.length} of {MAX_COMPARE} selected
                </span>
              )}
              {selected.map((s) => (
                <Button
                  key={`${s.category}/${s.id}`}
                  size="sm"
                  variant="ghost"
                  className="bg-accent-soft"
                  aria-label={`Remove ${s.name} (${CATEGORY_LABELS[s.category]})`}
                  onClick={() => {
                    toggle(s);
                    compareButton.current?.focus();
                  }}
                >
                  {s.name}
                  <span aria-hidden>×</span>
                </Button>
              ))}
              {selected.length >= 2 && (
                <Button
                  size="sm"
                  onClick={() => {
                    comparison.current?.focus();
                    comparison.current?.scrollIntoView?.();
                  }}
                >
                  Show comparison
                </Button>
              )}
            </div>
            {/* Always there, so that a screen reader hears the message appear. */}
            <p role="status" className="text-13 text-warn empty:-mt-2">
              {refused ? COMPARE_FULL : ""}
            </p>
          </div>

          <Tabs
            value={tab}
            onValueChange={showTab}
            items={CATEGORIES.map((value) => ({
              value,
              label: CATEGORY_LABELS[value],
              count: shown.filter((s) => s.category === value).length,
            }))}
          >
            {inTab.length ? (
              <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {inTab.map((s) => {
                  const ref = { category: s.category, id: s.id };
                  return (
                    <li key={`${s.category}/${s.id}`} className="min-w-0">
                      <StrategyCard
                        strategy={s}
                        compare={comparing}
                        selected={chosen.some((c) => sameStrategy(c, ref))}
                        onClick={() =>
                          comparing ? toggle(ref) : showStrategy(ref)
                        }
                      />
                    </li>
                  );
                })}
              </ul>
            ) : (
              <EmptyState
                title="No strategies match your filters."
                action={
                  <Button size="sm" onClick={() => setFilters(NO_FILTERS)}>
                    Clear filters
                  </Button>
                }
              />
            )}
          </Tabs>

          {comparing && (
            <section
              ref={comparison}
              tabIndex={-1}
              aria-labelledby="guide-comparison"
              className="mt-6 scroll-mt-40"
            >
              <h2 id="guide-comparison" className="mb-2 text-base font-semibold">
                Comparison
              </h2>
              {selected.length >= 2 ? (
                <CompareTable strategies={selected} />
              ) : (
                <p className="text-muted">
                  Select 2 or 3 strategies to compare them.
                </p>
              )}
            </section>
          )}
        </>
      ) : list.error ? (
        <ErrorState error={list.error} onRetry={() => list.refetch()} />
      ) : (
        <LoadingState label="Loading the guide" />
      )}
      <StrategyDrawer strategy={open} onClose={close} onSelect={showStrategy} />
    </>
  );
}
