"use client";

import { useState } from "react";

import { NumberField } from "@/components/builder/config/fields";
import { techniqueContext } from "@/components/builder/node-info";
import type { NodeConfigProps } from "@/components/builder/slots";
import { Field, Input, Select } from "@/components/ui/field";
import { $api } from "@/lib/api/client";
import { defaultConfigFor } from "@/lib/smart-defaults";
import { withPrimary } from "@/lib/technique-ops";

/** The methods that take a model; the API refuses one for any other. */
const TAKES_MODEL = ["cross_encoder", "bge", "llm_pointwise", "llm_listwise"];

export function RerankerForm({
  nodeId,
  config,
  onChange,
  vocabulary,
}: NodeConfigProps) {
  const context = techniqueContext(vocabulary, "reranker");
  const primary =
    (config.primary as string | undefined) ?? context.defaultPrimary;
  const methods = (vocabulary.stages.reranking ?? []).filter(
    (t) => t.origin === "registry" && t.id !== "none",
  );
  const current = methods.find((t) => t.id === primary);
  const listed = $api.useQuery("get", "/api/v1/rerank/methods");
  const details = listed.data?.methods.find((m) => m.name === primary);
  const defaults = defaultConfigFor("reranker", vocabulary);
  const topN = Number(config.top_n ?? defaults.top_n ?? 20);
  const topK = Number(config.top_k ?? defaults.top_k ?? 5);
  const model = (config.model as string | null | undefined) ?? null;
  const [note, setNote] = useState<string | null>(null);

  // What can be chosen by name: the method's own models, or the server's language models.
  const known = details?.models.length
    ? details.models
    : primary.startsWith("llm_")
      ? (vocabulary.llm.models ?? [])
      : null;
  const usual = details?.default_model
    ? `Method default (${details.default_model})`
    : "Method default";

  return (
    <div className="flex min-w-0 flex-col gap-3">
      <Field
        label="Method"
        hint={
          current && !current.available ? current.reason : current?.description
        }
      >
        <Select
          className="w-full"
          value={primary}
          onChange={(event) => {
            const chosen = withPrimary(config, event.target.value, context);
            const parameters = Object.keys(
              (config.parameters as object | undefined) ?? {},
            );
            setNote(
              model !== null || parameters.length > 0
                ? "The model and parameters of the previous method were removed."
                : null,
            );
            onChange({
              primary: chosen.primary,
              ...(chosen.techniques ? { techniques: chosen.techniques } : {}),
              ...("model" in chosen ? { model: chosen.model } : {}),
              ...("parameters" in chosen
                ? { parameters: chosen.parameters }
                : {}),
            });
          }}
        >
          {!current && <option value={primary}>{primary}</option>}
          {methods.map((t) => (
            <option key={t.id} value={t.id} disabled={!t.available}>
              {t.label}
              {t.available ? "" : " (unavailable)"}
            </option>
          ))}
        </Select>
      </Field>
      {note && (
        <p role="status" className="text-13">
          {note}
        </p>
      )}
      {TAKES_MODEL.includes(primary) &&
        (known ? (
          <Field label="Model">
            <Select
              className="w-full"
              value={model ?? ""}
              onChange={(event) =>
                onChange({ model: event.target.value || null })
              }
            >
              <option value="">{usual}</option>
              {model !== null && !known.includes(model) && (
                <option value={model}>{model}</option>
              )}
              {known.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </Select>
          </Field>
        ) : (
          <Field label="Model" hint={`Empty is: ${usual}.`}>
            <Input
              key={nodeId}
              className="w-full"
              maxLength={200}
              value={model ?? ""}
              onChange={(event) =>
                onChange({ model: event.target.value || null })
              }
            />
          </Field>
        ))}
      <NumberField
        label="Candidates to rerank (top N)"
        value={topN}
        min={1}
        max={50}
        problem={(n) =>
          n < topK ? `${topK} are kept, so use ${topK} or more` : null
        }
        onCommit={(value) => onChange({ top_n: value })}
      />
      <NumberField
        label="Results to keep (top K)"
        value={topK}
        min={1}
        max={50}
        problem={(k) =>
          k > topN ? `Only ${topN} are reranked, so keep ${topN} or fewer` : null
        }
        onCommit={(value) => onChange({ top_k: value })}
      />
    </div>
  );
}
