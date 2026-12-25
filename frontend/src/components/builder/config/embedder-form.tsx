"use client";

import { DefaultNote } from "@/components/builder/config/fields";
import type { NodeConfigProps } from "@/components/builder/slots";
import { Facts } from "@/components/project/facts";
import { Field, Select } from "@/components/ui/field";
import type { Vocabulary } from "@/lib/api/types";
import { formatCount } from "@/lib/format";

/** An entry of the embedding catalogue, as far as this form reads it. */
interface Model {
  id: string;
  provider: string;
  name: string;
  dimensions: number;
  quality_tier: string;
  cost_per_million_tokens: number | null;
  price_verified: boolean;
  available: boolean;
  unavailable_reason: string | null;
}

/** The models this build knows. A recommender's own name has no catalogue entry. */
function catalogueOf(vocabulary: Vocabulary): Model[] {
  return (vocabulary.stages.embedding ?? []).flatMap((technique) => {
    const entry = (technique as { catalogue?: Model | null }).catalogue;
    return technique.origin === "registry" && entry ? [entry] : [];
  });
}

/** A self-hosted model has no price, which costs nothing. */
function price({ cost_per_million_tokens: cost, price_verified }: Model) {
  if (!cost) return "Free";
  return `$${cost} per 1M tokens${price_verified ? "" : ", price not verified"}`;
}

export function EmbedderForm({
  config,
  onChange,
  vocabulary,
}: NodeConfigProps) {
  const models = catalogueOf(vocabulary);
  const server = String(vocabulary.defaults.embedding_model ?? "");
  const chosen = (config.model as string | null | undefined) ?? null;
  const entry = models.find((m) => m.id === (chosen ?? server));
  const provider = chosen === null ? "" : (entry?.provider ?? "unknown");
  const providers = [...new Set(models.map((m) => m.provider))];
  const first = (name: string) =>
    models.find((m) => m.provider === name && m.available);

  return (
    <div className="flex min-w-0 flex-col gap-3">
      <Field
        label="Provider"
        hint={
          <DefaultNote
            name="embedding_model"
            value={chosen}
            vocabulary={vocabulary}
          />
        }
      >
        <Select
          className="w-full"
          value={provider}
          onChange={(event) => {
            const name = event.target.value;
            if (name === "") onChange({ model: null });
            else if (first(name)) onChange({ model: first(name)!.id });
          }}
        >
          <option value="">Server default ({server})</option>
          {providers.map((name) => (
            <option key={name} value={name} disabled={!first(name)}>
              {name}
              {first(name) ? "" : " (unavailable)"}
            </option>
          ))}
          {provider === "unknown" && (
            <option value="unknown">Not in the catalogue</option>
          )}
        </Select>
      </Field>
      {chosen !== null && (
        <Field label="Model">
          <Select
            className="w-full"
            value={chosen}
            onChange={(event) => onChange({ model: event.target.value })}
          >
            {!entry && <option value={chosen}>{chosen}</option>}
            {models
              .filter((m) => m.provider === provider)
              .map((m) => (
                <option key={m.id} value={m.id} disabled={!m.available}>
                  {m.name}
                  {m.available ? "" : " (unavailable)"}
                </option>
              ))}
          </Select>
        </Field>
      )}
      {entry ? (
        <Facts
          items={[
            ["Dimensions", formatCount(entry.dimensions)],
            ["Price", price(entry)],
            ["Quality", entry.quality_tier],
            [
              "Availability",
              entry.available
                ? "Available"
                : (entry.unavailable_reason ?? "Unavailable"),
            ],
          ]}
        />
      ) : (
        <p className="text-13">Details of this model are not available.</p>
      )}
    </div>
  );
}
