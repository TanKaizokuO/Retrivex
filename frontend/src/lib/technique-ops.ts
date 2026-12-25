/**
 * The technique list of a chunker, retriever or reranker node. Only the primary runs; it is in the
 * list and enabled, and at least one technique stays enabled. A new primary that rewrites the
 * question itself drops an added rewrite it excludes. Each operation returns the config it
 * was given when it may not or need not change it, and keeps every other key. Pure.
 */
import type { components } from "@/lib/api/schema";
import { AUGMENTED } from "@/lib/query-options";

export type TechniqueRow = components["schemas"]["TechniqueRow"];

export const MAX_TECHNIQUES = 20;

export type Config = Record<string, unknown>;

export interface TechniqueContext {
  /** The primary the server takes for a config that names none. */
  defaultPrimary: string;
  /** A reranker's `model` and `parameters` belong to its primary. */
  reranker?: boolean;
}

/** The list as the server reads it: an empty one is the primary alone. */
export function techniqueList(
  config: Config,
  { defaultPrimary }: TechniqueContext,
): { primary: string; rows: TechniqueRow[] } {
  const stored = config.techniques as TechniqueRow[] | undefined;
  const primary =
    (config.primary as string | undefined) ?? stored?.[0]?.id ?? defaultPrimary;
  const rows = stored?.length
    ? stored
    : primary
      ? [{ id: primary, enabled: true, confidence: 0, reasoning: "" }]
      : [];
  return { primary, rows };
}

/** The config without an added rewrite that its primary, rewriting itself, excludes. */
export function withoutExcluded(config: Config): Config {
  const own = AUGMENTED[config.primary as string];
  return own && config.augmentation && config.augmentation !== own
    ? { ...config, augmentation: null }
    : config;
}

function write(
  config: Config,
  context: TechniqueContext,
  primary: string,
  techniques: TechniqueRow[],
): Config {
  const before = techniqueList(config, context).primary;
  const written: Config = { ...config, primary, techniques };
  const next = primary === before ? written : withoutExcluded(written);
  if (context.reranker && primary !== before) {
    if ("model" in next) next.model = null;
    if ("parameters" in next) next.parameters = {};
  }
  return next;
}

/** The enabled technique that takes over from the one at `index`: the next one, else the first. */
function successor(rows: TechniqueRow[], index: number): TechniqueRow | null {
  const enabled = (row: TechniqueRow, at: number) => row.enabled && at !== index;
  return (
    rows.find((row, at) => at > index && enabled(row, at)) ??
    rows.find(enabled) ??
    null
  );
}

/** False for the last enabled technique, which can be neither disabled nor removed. */
export function canDrop(
  config: Config,
  id: string,
  context: TechniqueContext,
): boolean {
  const { rows } = techniqueList(config, context);
  return rows.some((row) => row.id !== id && row.enabled);
}

export function addTechnique(
  config: Config,
  id: string,
  context: TechniqueContext,
): Config {
  const { primary, rows } = techniqueList(config, context);
  if (rows.length >= MAX_TECHNIQUES || rows.some((row) => row.id === id)) {
    return config;
  }
  const added = { id, enabled: true, confidence: 0, reasoning: "" };
  return write(config, context, primary, [...rows, added]);
}

export function toggleTechnique(
  config: Config,
  id: string,
  context: TechniqueContext,
): Config {
  const { primary, rows } = techniqueList(config, context);
  const index = rows.findIndex((row) => row.id === id);
  const row = rows[index];
  if (!row || (row.enabled && !canDrop(config, id, context))) return config;
  const next = rows.map((r, at) =>
    at === index ? { ...r, enabled: !r.enabled } : r,
  );
  const promoted =
    id === primary && row.enabled
      ? (successor(next, index)?.id ?? primary)
      : primary;
  return write(config, context, promoted, next);
}

export function setPrimaryTechnique(
  config: Config,
  id: string,
  context: TechniqueContext,
): Config {
  const { primary, rows } = techniqueList(config, context);
  if (id === primary || !rows.some((row) => row.id === id)) return config;
  const next = rows.map((r) => (r.id === id ? { ...r, enabled: true } : r));
  return write(config, context, id, next);
}

/**
 * Makes `id` the technique that runs, listing it first if needed. A node with one technique of
 * no reasoning changes it in place; the others keep their list, and a full one gives up its last.
 */
export function withPrimary(
  config: Config,
  id: string,
  context: TechniqueContext,
): Config {
  const { primary, rows } = techniqueList(config, context);
  if (id === primary) return config;
  if (rows.some((row) => row.id === id)) {
    return setPrimaryTechnique(config, id, context);
  }
  const added = { id, enabled: true, confidence: 0, reasoning: "" };
  const [only] = rows;
  const bare = rows.length === 1 && !only.confidence && !only.reasoning;
  const kept = bare ? [] : rows.slice(0, MAX_TECHNIQUES - 1);
  return write(config, context, id, [...kept, added]);
}

export function removeTechnique(
  config: Config,
  id: string,
  context: TechniqueContext,
): Config {
  const { primary, rows } = techniqueList(config, context);
  const index = rows.findIndex((row) => row.id === id);
  const row = rows[index];
  // A disabled one can always go: what is enabled stays.
  if (!row || (row.enabled && !canDrop(config, id, context))) return config;
  const promoted =
    id === primary ? (successor(rows, index)?.id ?? primary) : primary;
  return write(
    config,
    context,
    promoted,
    rows.filter((_, at) => at !== index),
  );
}
