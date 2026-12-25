"use client";

import { NumberField } from "@/components/builder/config/fields";
import { STUB_MODEL } from "@/components/builder/node-info";
import type { NodeConfigProps } from "@/components/builder/slots";
import { ProviderBadge } from "@/components/provider-badge";
import { Button } from "@/components/ui/button";
import { Field, Select, Textarea } from "@/components/ui/field";
import { $api } from "@/lib/api/client";
import { defaultConfigFor } from "@/lib/smart-defaults";

export function GeneratorForm({
  config,
  onChange,
  vocabulary,
}: NodeConfigProps) {
  const { configured, default_model: server } = vocabulary.llm;
  const models = vocabulary.llm.models ?? [];
  const model = (config.model as string | null | undefined) ?? null;
  const pricing = $api.useQuery("get", "/api/v1/cost/pricing");
  const used = model ?? server;
  const price = pricing.data?.llm_models.find((p) => p.model === used);
  const defaults = defaultConfigFor("generator", vocabulary);
  const prompt = (config.system_prompt as string | null | undefined) ?? "";

  return (
    <div className="flex min-w-0 flex-col gap-3">
      {configured ? (
        <Field label="Model">
          <Select
            className="w-full"
            value={model ?? ""}
            onChange={(event) =>
              onChange({ model: event.target.value || null })
            }
          >
            <option value="">
              Server default{server ? ` (${server})` : ""}
            </option>
            {model !== null && !models.includes(model) && (
              <option value={model}>{model}</option>
            )}
            {models.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </Select>
        </Field>
      ) : (
        <div className="flex flex-col items-start gap-1 text-13">
          <p className="text-xs font-medium">Model</p>
          <ProviderBadge provider="fake" stub={STUB_MODEL} />
          <p>No language model is configured on this server.</p>
          {model !== null && (
            <Button size="sm" onClick={() => onChange({ model: null })}>
              Remove the stored model {model}
            </Button>
          )}
        </div>
      )}
      {configured && (
        <p className="text-13">
          {price
            ? price.free
              ? "Free"
              : `$${price.input_per_million_tokens} in, $${price.output_per_million_tokens} out, per 1M tokens${pricing.data!.verified ? "" : ", price not verified"}`
            : pricing.isPending
              ? "Loading the price"
              : "Price not available"}
        </p>
      )}
      <NumberField
        label="Temperature"
        value={Number(config.temperature ?? defaults.temperature ?? 0.7)}
        min={0}
        max={2}
        step={0.05}
        integer={false}
        slider
        onCommit={(value) => onChange({ temperature: value })}
      />
      <NumberField
        label="Longest answer (tokens)"
        value={Number(config.max_tokens ?? defaults.max_tokens ?? 512)}
        min={1}
        max={4096}
        onCommit={(value) => onChange({ max_tokens: value })}
      />
      <Field
        label="System prompt"
        hint="Added to the built-in rules. Up to 4,000 characters."
      >
        <Textarea
          rows={5}
          className="w-full"
          dir="auto"
          maxLength={4000}
          value={prompt}
          onChange={(event) =>
            onChange({ system_prompt: event.target.value || null })
          }
        />
      </Field>
    </div>
  );
}
