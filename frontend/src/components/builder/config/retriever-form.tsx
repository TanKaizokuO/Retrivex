"use client";

import { useState } from "react";

import { DefaultNote, NumberField } from "@/components/builder/config/fields";
import { techniqueContext } from "@/components/builder/node-info";
import type { NodeConfigProps } from "@/components/builder/slots";
import { Field, Select } from "@/components/ui/field";
import {
  AUGMENTED,
  augmentationOptions,
  strategyOptions,
} from "@/lib/query-options";
import { defaultConfigFor } from "@/lib/smart-defaults";
import { withPrimary } from "@/lib/technique-ops";

export function RetrieverForm({
  config,
  onChange,
  vocabulary,
}: NodeConfigProps) {
  const context = techniqueContext(vocabulary, "retriever");
  const primary =
    (config.primary as string | undefined) ?? context.defaultPrimary;
  const options = strategyOptions(vocabulary);
  const current = options.find((o) => o.value === primary);
  const defaults = defaultConfigFor("retriever", vocabulary);
  const share = (key: "alpha" | "mmr_lambda", fallback: number) =>
    Number(config[key] ?? defaults[key] ?? fallback);
  const topK = (config.top_k as number | null | undefined) ?? null;
  const augmentation = (config.augmentation as string | null) ?? null;
  const own = AUGMENTED[primary];
  // A stored pipeline may hold both, which cannot run: the rewrite is shown, to be removed.
  const clash = Boolean(own && augmentation && augmentation !== own);
  const [note, setNote] = useState<string | null>(null);

  return (
    <div className="flex min-w-0 flex-col gap-3">
      <Field
        label="Strategy"
        hint={current && !current.available ? current.reason : undefined}
      >
        <Select
          className="w-full"
          value={primary}
          onChange={(event) => {
            const chosen = withPrimary(config, event.target.value, context);
            const removed = chosen.augmentation !== config.augmentation;
            setNote(
              removed
                ? "This strategy rewrites the question itself, so the added rewrite was removed."
                : null,
            );
            onChange({
              primary: chosen.primary,
              ...(chosen.techniques ? { techniques: chosen.techniques } : {}),
              ...(removed ? { augmentation: chosen.augmentation } : {}),
            });
          }}
        >
          {!current && <option value={primary}>{primary}</option>}
          {options.map((o) => (
            <option key={o.value} value={o.value} disabled={!o.available}>
              {o.label}
              {o.available ? "" : " (unavailable)"}
            </option>
          ))}
        </Select>
      </Field>
      <NumberField
        label="Results (top K)"
        value={topK}
        min={1}
        max={50}
        optional="Auto"
        hint={
          <DefaultNote name="top_k" value={topK} vocabulary={vocabulary} />
        }
        onCommit={(value) => onChange({ top_k: value })}
      />
      {primary === "hybrid" && (
        <NumberField
          label="Alpha (1 is meaning only, 0 is words only)"
          value={share("alpha", 0.7)}
          min={0}
          max={1}
          step={0.05}
          integer={false}
          slider
          hint={
            <DefaultNote
              name="alpha"
              value={share("alpha", 0.7)}
              vocabulary={vocabulary}
            />
          }
          onCommit={(value) => onChange({ alpha: value })}
        />
      )}
      {primary === "mmr" && (
        <NumberField
          label="Lambda (1 is relevance only, 0 is variety only)"
          value={share("mmr_lambda", 0.5)}
          min={0}
          max={1}
          step={0.05}
          integer={false}
          slider
          hint={
            <DefaultNote
              name="mmr_lambda"
              value={share("mmr_lambda", 0.5)}
              vocabulary={vocabulary}
            />
          }
          onCommit={(value) => onChange({ mmr_lambda: value })}
        />
      )}
      <Field
        label="Question rewrite"
        hint={
          clash
            ? "This strategy rewrites the question itself, so the pipeline cannot run with this one as well. Choose None."
            : own
              ? "This strategy rewrites the question itself."
              : undefined
        }
      >
        <Select
          className="w-full"
          value={(clash ? augmentation : (own ?? augmentation)) ?? ""}
          disabled={Boolean(own) && !clash}
          onChange={(event) =>
            onChange({ augmentation: event.target.value || null })
          }
        >
          <option value="">None</option>
          {augmentationOptions(vocabulary).map((o) => (
            <option key={o.value} value={o.value} disabled={!o.available}>
              {o.label}
              {o.available ? "" : " (unavailable)"}
            </option>
          ))}
        </Select>
      </Field>
      {note && (
        <p role="status" className="text-13">
          {note}
        </p>
      )}
    </div>
  );
}
