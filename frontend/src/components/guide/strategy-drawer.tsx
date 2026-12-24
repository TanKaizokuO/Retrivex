"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";

import { StrategyBadges } from "@/components/guide/strategy-card";
import { ErrorState, LoadingState } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Drawer } from "@/components/ui/drawer";
import { $api } from "@/lib/api/client";
import { toApiError } from "@/lib/api/errors";
import type { Strategy } from "@/lib/api/types";
import {
  ACCURACY_LABELS,
  CATEGORY_LABELS,
  COMPLEXITY_LABELS,
  COST_LABELS,
  isStrategyId,
  LATENCY_LABELS,
  type StrategyRef,
} from "@/lib/guide";

export const NOT_IN_GUIDE = "This strategy is not in the guide";

function Section({
  title,
  children,
}: {
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section className="mt-4">
      <h3 className="mb-1 text-13 font-semibold">{title}</h3>
      {children}
    </section>
  );
}

function Bullets({ items }: { items: string[] }) {
  return (
    <ul className="list-disc pl-4 text-13">
      {items.map((item) => (
        <li key={item}>{item}</li>
      ))}
    </ul>
  );
}

function ExampleConfig({ config }: { config: Strategy["example_config"] }) {
  const text = JSON.stringify(config, null, 2);
  // An object, so that a second copy starts the two seconds again.
  const [result, setResult] = useState<{ ok: boolean } | null>(null);
  useEffect(() => {
    if (!result) return;
    const timer = setTimeout(() => setResult(null), 2000);
    return () => clearTimeout(timer);
  }, [result]);
  const copy = async () => {
    try {
      // `clipboard` is missing on a page served without TLS.
      await navigator.clipboard.writeText(text);
      setResult({ ok: true });
    } catch {
      setResult({ ok: false });
    }
  };
  const label = !result ? "Copy" : result.ok ? "Copied" : "Copy failed";
  return (
    <Section title="Example config">
      <pre className="rounded-sm bg-sunken p-2 font-mono text-xs break-words whitespace-pre-wrap">
        {text}
      </pre>
      <Button size="sm" className="mt-2" onClick={copy}>
        {label}
      </Button>
      <span role="status" className="sr-only">
        {result ? label : ""}
      </span>
    </Section>
  );
}

function Pairs({
  strategy,
  onSelect,
}: {
  strategy: StrategyRef;
  onSelect: (strategy: StrategyRef) => void;
}) {
  const pairs = $api.useQuery(
    "get",
    "/api/v1/guide/strategies/{strategy_id}/pairs",
    {
      params: {
        path: { strategy_id: strategy.id },
        query: { category: strategy.category },
      },
    },
  );
  return (
    <Section title="Pairs well with">
      {pairs.data ? (
        pairs.data.items.length ? (
          <ul className="flex flex-col items-start gap-1">
            {pairs.data.items.map((pair) => (
              <li
                key={`${pair.category}/${pair.id}`}
                className="flex flex-wrap items-center gap-2"
              >
                <button
                  type="button"
                  className="link min-h-6 cursor-pointer rounded-sm text-left text-13"
                  onClick={() =>
                    onSelect({ category: pair.category, id: pair.id })
                  }
                >
                  {pair.name}
                </button>
                <span className="text-xs text-muted">
                  {CATEGORY_LABELS[pair.category]}
                </span>
                {!pair.available && <Badge tone="warn">Unavailable</Badge>}
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-13 text-muted">None listed.</p>
        )
      ) : pairs.error ? (
        <ErrorState error={pairs.error} onRetry={() => pairs.refetch()} />
      ) : (
        <LoadingState label="Loading pairs" />
      )}
    </Section>
  );
}

function Entry({
  entry,
  strategy,
  onSelect,
}: {
  entry: Strategy;
  strategy: StrategyRef;
  onSelect: (strategy: StrategyRef) => void;
}) {
  // Another strategy starts at the top, not where the last one was scrolled to.
  const top = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    top.current?.scrollIntoView?.({ block: "start" });
  }, []);
  const tiles = [
    ["Complexity", COMPLEXITY_LABELS[entry.complexity]],
    ["Latency", LATENCY_LABELS[entry.latency]],
    ["Cost", COST_LABELS[entry.cost]],
    ["Accuracy tier", ACCURACY_LABELS[entry.accuracy_tier]],
  ];
  return (
    <div ref={top}>
      <div className="flex flex-wrap items-center gap-1">
        <Badge tone="accent">{CATEGORY_LABELS[entry.category]}</Badge>
        <StrategyBadges strategy={entry} />
      </div>
      {!entry.available && (
        <p className="mt-2 rounded-sm bg-warn-soft p-2 text-13 text-warn">
          Unavailable: {entry.unavailable_reason ?? "no reason was given"}
        </p>
      )}
      <p className="mt-3 text-13">{entry.summary}</p>
      <p className="mt-1 text-13 text-muted">{entry.guidance}</p>
      <dl className="mt-3 grid grid-cols-2 gap-2">
        {tiles.map(([label, value]) => (
          <div key={label} className="rounded-sm border border-border p-2">
            <dt className="text-xs text-muted">{label}</dt>
            <dd className="font-medium">{value}</dd>
          </div>
        ))}
      </dl>
      <Section title="When to use">
        <Bullets items={entry.use_when} />
      </Section>
      <Section title="When not to use">
        <Bullets items={entry.avoid_when} />
      </Section>
      <Section title="Best for">
        <Bullets items={entry.best_for} />
      </Section>
      <Section title="Tradeoffs">
        <p className="text-13">{entry.tradeoffs}</p>
      </Section>
      <Pairs strategy={strategy} onSelect={onSelect} />
      <Section title="Pro tip">
        <p className="text-13">{entry.pro_tip}</p>
      </Section>
      <ExampleConfig config={entry.example_config} />
      <Section title="Decision factors">
        <Bullets items={entry.decision_factors} />
      </Section>
    </div>
  );
}

/**
 * One guide entry in a drawer, open while `strategy` is set. It fetches what it shows and knows
 * nothing of the guide page: the builder opens it too. `strategy.id` may be any registry id or
 * alias of the category. `onSelect` is called for a paired strategy; show it by passing it back.
 */
export function StrategyDrawer({
  strategy,
  onClose,
  onSelect,
}: {
  strategy: StrategyRef | null;
  onClose: () => void;
  onSelect: (strategy: StrategyRef) => void;
}) {
  const valid = strategy !== null && isStrategyId(strategy.id);
  const entry = $api.useQuery(
    "get",
    "/api/v1/guide/strategies/{strategy_id}",
    {
      params: {
        path: { strategy_id: strategy?.id ?? "" },
        query: { category: strategy?.category },
      },
    },
    { enabled: valid },
  );
  const unknown =
    strategy !== null &&
    (!valid || (!entry.data && toApiError(entry.error).status === 404));
  const data = valid ? entry.data : undefined;
  return (
    <Drawer
      open={strategy !== null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={data?.name ?? "Strategy"}
    >
      {strategy === null ? null : unknown ? (
        <p role="status">{NOT_IN_GUIDE}</p>
      ) : data ? (
        <Entry
          key={`${strategy.category}/${strategy.id}`}
          entry={data}
          strategy={strategy}
          onSelect={onSelect}
        />
      ) : entry.error ? (
        <ErrorState error={entry.error} onRetry={() => entry.refetch()} />
      ) : (
        <LoadingState label="Loading the strategy" />
      )}
    </Drawer>
  );
}
