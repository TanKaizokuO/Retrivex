"use client";

import {
  useEffect,
  useEffectEvent,
  useState,
  type ReactNode,
} from "react";

import { Badge } from "@/components/ui/badge";
import { Field, Input } from "@/components/ui/field";
import type { Vocabulary } from "@/lib/api/types";
import { toNumber } from "@/lib/query-options";
import { badgeFor } from "@/lib/smart-defaults";

/** "Recommended" or "Auto" with its reason, while the field holds the server's default. */
export function DefaultNote({
  name,
  value,
  vocabulary,
}: {
  name: string;
  value: unknown;
  vocabulary: Vocabulary;
}) {
  const badge = badgeFor(name, value, vocabulary);
  if (!badge) return null;
  return (
    <span className="flex flex-wrap items-center gap-1">
      <Badge tone="info">{badge.label}</Badge>
      <span>{badge.reason}</span>
    </span>
  );
}

/**
 * A number within limits. What cannot be saved is not taken into the pipeline: the field keeps
 * what was typed and says so.
 */
export function NumberField({
  label,
  value,
  min,
  max,
  step,
  slider = false,
  integer = true,
  optional,
  hint,
  problem,
  onCommit,
}: {
  label: string;
  value: number | null;
  min: number;
  max: number;
  step?: number;
  slider?: boolean;
  integer?: boolean;
  /** An empty field is allowed and means null; this is what it shows. */
  optional?: string;
  hint?: ReactNode;
  /** A further rule than the limits; its message, or null. */
  problem?: (value: number) => string | null;
  onCommit: (value: number | null) => void;
}) {
  // What was typed, for as long as the pipeline holds the value it was typed over.
  const [draft, setDraft] = useState<{
    text: string;
    over: number | null;
    /** The browser cannot read what was typed, and reports it as empty. */
    unread?: boolean;
  } | null>(null);
  const current = draft && Object.is(draft.over, value) ? draft : null;
  const live = current?.text ?? null;
  const text = live ?? (value === null ? "" : String(value));

  const kind = integer ? "a whole number" : "a number";
  const wrong = { error: `Use ${kind} from ${min} to ${max}` };
  const read = (raw: string): { value: number | null } | { error: string } => {
    if (raw.trim() === "" && optional !== undefined) return { value: null };
    const parsed = toNumber(raw);
    if (
      parsed === null ||
      parsed < min ||
      parsed > max ||
      (integer && !Number.isInteger(parsed))
    ) {
      return wrong;
    }
    const error = problem?.(parsed);
    return error ? { error } : { value: parsed };
  };

  /** "8e" reads as an empty value: without this it would be taken for Auto. */
  const unreadable = (input: HTMLInputElement) => {
    if (!input.validity?.badInput) return false;
    setDraft({ text: input.value, over: value, unread: true });
    return true;
  };

  const type = (raw: string) => {
    const result = read(raw);
    if ("error" in result) {
      setDraft({ text: raw, over: value });
      return;
    }
    setDraft({ text: raw, over: result.value });
    if (!Object.is(result.value, value)) onCommit(result.value);
  };

  const shown = current ? (current.unread ? wrong : read(current.text)) : null;
  // Refused for another field's sake, and that field has changed since: it can be taken now.
  const allowed =
    shown && "value" in shown && !Object.is(shown.value, value)
      ? shown.value
      : undefined;
  const take = useEffectEvent(onCommit);
  useEffect(() => {
    if (allowed !== undefined) take(allowed);
  }, [allowed]);
  const error =
    shown && "error" in shown ? `${shown.error}. Not applied.` : undefined;

  return (
    <Field label={label} hint={hint} error={error}>
      <div className="flex min-w-0 items-center gap-2">
        {slider ? (
          <input
            type="range"
            aria-label={`${label}, slider`}
            min={min}
            max={max}
            step={step}
            value={value ?? min}
            onChange={(event) => type(event.target.value)}
            className="min-w-0 flex-1 cursor-pointer accent-accent"
          />
        ) : null}
        <Input
          type="number"
          inputMode={integer ? "numeric" : "decimal"}
          min={min}
          max={max}
          step={step}
          placeholder={optional}
          value={text}
          onChange={(event) => {
            if (!unreadable(event.target)) type(event.target.value);
          }}
          // Typed into an empty field, such text changes no value and so raises no change.
          onBlur={(event) => unreadable(event.target)}
          className="w-20"
        />
      </div>
    </Field>
  );
}
