"use client";

import { Field, Input, Select } from "@/components/ui/field";
import {
  chunkers,
  MAX_SIZE,
  MIN_SIZE,
  paramsOf,
  type ChunkConfigForm,
  type ConfigErrors,
  type NumberParam,
} from "@/lib/chunk-config";
import type { Vocabulary } from "@/lib/api/types";

interface Control {
  label: string;
  hint?: string;
  min: number;
  max?: number;
  slider?: { min: number; max: number; step: number };
}

const CONTROLS: Record<NumberParam, Control> = {
  chunk_size: {
    label: "Chunk size (characters)",
    min: MIN_SIZE,
    max: MAX_SIZE,
    slider: { min: 128, max: 2048, step: 64 },
  },
  overlap: {
    label: "Overlap (characters)",
    min: 0,
    slider: { min: 0, max: 512, step: 16 },
  },
  threshold_percentile: {
    label: "Breakpoint percentile",
    hint: "A split needs a bigger change than this share of all changes.",
    min: 0,
    max: 100,
    slider: { min: 0, max: 100, step: 1 },
  },
  min_chunk_size: { label: "Minimum chunk size (characters)", min: 10 },
  window_size: {
    label: "Window size (sentences)",
    hint: "0 uses the method's default.",
    min: 0,
    max: 1000,
  },
  window_overlap: { label: "Window overlap (sentences)", min: 0, max: 1000 },
};

export interface ChunkConfigPanelProps {
  vocabulary: Vocabulary;
  form: ChunkConfigForm;
  errors: ConfigErrors;
  onChange: (form: ChunkConfigForm) => void;
}

/** The method and the settings it reads, and no others. */
export function ChunkConfigPanel({
  vocabulary,
  form,
  errors,
  onChange,
}: ChunkConfigPanelProps) {
  const methods = chunkers(vocabulary);
  const technique = methods.find((t) => t.id === form.method);
  const set = (name: keyof ChunkConfigForm, value: string) =>
    onChange({ ...form, [name]: value });
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <Field label="Method" hint={technique?.description}>
        <Select
          value={form.method}
          onChange={(e) => set("method", e.target.value)}
        >
          {methods.map((t) => (
            <option key={t.id} value={t.id} disabled={!t.available}>
              {t.label}
              {t.available ? "" : " (unavailable)"}
            </option>
          ))}
        </Select>
      </Field>
      {paramsOf(vocabulary, form.method).map((param) => {
        if (param === "base_method") {
          return (
            <Field key={param} label="Base method" error={errors.base_method}>
              <Select
                value={form.base_method}
                onChange={(e) => set("base_method", e.target.value)}
              >
                {methods
                  .filter((t) => t.id !== "contextual")
                  .map((t) => (
                    <option key={t.id} value={t.id} disabled={!t.available}>
                      {t.label}
                    </option>
                  ))}
              </Select>
            </Field>
          );
        }
        const { label, hint, min, max, slider } = CONTROLS[param];
        return (
          <Field key={param} label={label} hint={hint} error={errors[param]}>
            <div className="flex min-w-0 items-center gap-2">
              {slider ? (
                // A value off the slider's steps stays as typed until the slider is moved.
                <input
                  type="range"
                  aria-label={`${label}, slider`}
                  {...slider}
                  value={Number(form[param]) || 0}
                  onChange={(e) => set(param, e.target.value)}
                  className="min-w-0 flex-1 cursor-pointer accent-accent"
                />
              ) : null}
              <Input
                type="number"
                inputMode="numeric"
                min={min}
                max={max}
                value={form[param]}
                onChange={(e) => set(param, e.target.value)}
                className="w-20"
              />
            </div>
          </Field>
        );
      })}
    </div>
  );
}
