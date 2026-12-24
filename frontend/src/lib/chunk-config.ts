/**
 * The chunking settings of the visualizer and the live preview: what the fields hold, what is sent
 * and what a link may carry. Which settings a method reads comes from the vocabulary. Pure.
 */
import type { components } from "@/lib/api/schema";
import type { Vocabulary } from "@/lib/api/types";

type Full = components["schemas"]["ChunkConfig"];

export type NumberParam =
  | "chunk_size"
  | "overlap"
  | "min_chunk_size"
  | "threshold_percentile"
  | "window_size"
  | "window_overlap";
export type ChunkParam = NumberParam | "base_method";

/** What the fields hold: a number is the text typed into its field. */
export type ChunkConfigForm = Record<NumberParam, string> &
  Pick<Full, "method" | "base_method">;

/** What is sent: the method and the settings it reads. The API fills in the rest. */
export type ChunkSettings = Partial<Full> & Pick<Full, "method">;

export type ConfigErrors = Partial<Record<ChunkParam, string>>;

/** The API's limits (`ChunkConfig`). */
export const MIN_SIZE = 32;
export const MAX_SIZE = 8192;
const MAX_WINDOW = 1000;
/** `DEFAULT_WINDOW` of the backend: what a window size of 0 means to sentence windows. */
const DEFAULT_WINDOW = 3;

const PARAMS: readonly ChunkParam[] = [
  "base_method",
  "chunk_size",
  "overlap",
  "min_chunk_size",
  "threshold_percentile",
  "window_size",
  "window_overlap",
];

/** The chunkers. A `recommender` entry is another name for a technique, not a chunker. */
export function chunkers(vocab: Vocabulary) {
  return (vocab.stages.chunking ?? []).filter(
    (technique) => technique.origin === "registry",
  );
}

export function paramsOf(vocab: Vocabulary, method: string): ChunkParam[] {
  const listed = chunkers(vocab).find((t) => t.id === method)?.params;
  return Array.isArray(listed)
    ? PARAMS.filter((param) => listed.includes(param))
    : [];
}

export function methodLabel(vocab: Vocabulary, method: string): string {
  return chunkers(vocab).find((t) => t.id === method)?.label ?? method;
}

const defaultOf = (vocab: Vocabulary, name: string, fallback: number) => {
  const value = vocab.defaults[name];
  return typeof value === "number" ? value : fallback;
};

export function defaultForm(vocab: Vocabulary): ChunkConfigForm {
  return {
    method: "recursive",
    base_method: "recursive",
    chunk_size: String(defaultOf(vocab, "chunk_size", 512)),
    overlap: String(defaultOf(vocab, "overlap", 50)),
    min_chunk_size: "100",
    threshold_percentile: "90",
    window_size: "0",
    window_overlap: "0",
  };
}

/** A whole number from a text field, or null. */
export function whole(text: string): number | null {
  return /^\s*\d{1,9}\s*$/.test(text) ? Number(text) : null;
}

export function configFor(
  method: string,
  form: ChunkConfigForm,
  vocab: Vocabulary,
): ChunkSettings {
  const listed = paramsOf(vocab, method);
  const config: Record<string, string | number> = { method };
  for (const param of listed) {
    // NaN for a field that holds no number, so that a check of the config still fails.
    config[param] =
      param === "base_method"
        ? form.base_method
        : (whole(form[param]) ?? Number.NaN);
  }
  // The API checks the default overlap against the size even for a method that ignores it.
  const size = Number(form.chunk_size);
  if (
    !listed.includes("overlap") &&
    defaultOf(vocab, "overlap", 50) > Math.floor(size / 2)
  ) {
    config.overlap = 0;
  }
  return config as unknown as ChunkSettings;
}

const range = (value: number | null, low: number, high: number) =>
  value === null || value < low || value > high
    ? `Use a whole number from ${low} to ${high}`
    : null;

/** A message for each listed setting of the form's method that the API would refuse. */
export function validateChunkConfig(
  form: ChunkConfigForm,
  vocab: Vocabulary,
): ConfigErrors {
  const listed = paramsOf(vocab, form.method);
  const errors: ConfigErrors = {};
  const size = whole(form.chunk_size);
  const window = whole(form.window_size);
  for (const param of listed) {
    let message: string | null = null;
    if (param === "base_method") {
      const known = chunkers(vocab).some((t) => t.id === form.base_method);
      if (!known || form.base_method === "contextual") {
        message = "Choose a base method";
      }
    } else if (param === "chunk_size") {
      message = range(size, MIN_SIZE, MAX_SIZE);
    } else if (param === "threshold_percentile") {
      message = range(whole(form[param]), 0, 100);
    } else if (param === "window_size") {
      message = range(window, 0, MAX_WINDOW);
    } else if (param === "min_chunk_size") {
      const value = whole(form[param]);
      if (value === null || value < 10) {
        message = "Use a whole number, 10 or more";
      }
    } else {
      // The two overlaps: at most half of what they overlap.
      const value = whole(form[param]);
      const of =
        param === "overlap" ? size : window === 0 ? DEFAULT_WINDOW : window;
      if (value === null) {
        message = "Use a whole number, 0 or more";
      } else if (of !== null && value > Math.floor(of / 2)) {
        const most = Math.floor(of / 2);
        message =
          param === "overlap"
            ? `Use at most half the size (${most})`
            : `Use at most half the window (${most})`;
      }
    }
    if (message) errors[param] = message;
  }
  return errors;
}

/** The fields that show a config, for checking one that was made elsewhere. */
export function formFromConfig(
  config: ChunkSettings,
  vocab: Vocabulary,
): ChunkConfigForm {
  const form = defaultForm(vocab);
  form.method = config.method;
  for (const param of PARAMS) {
    const value = config[param];
    if (value !== undefined) form[param] = String(value);
  }
  return form;
}

/** Whether a run may call a model, so it must be asked for by hand. */
export function needsModel(vocab: Vocabulary, config: ChunkSettings): boolean {
  const uses = (id: string | undefined) => {
    const technique = chunkers(vocab).find((t) => t.id === id);
    return Boolean(technique?.needs_llm || technique?.needs_embedder);
  };
  return (
    uses(config.method) ||
    (config.method === "contextual" && uses(config.base_method))
  );
}

export interface VisualizerParams {
  documentId: string | null;
  method: string | null;
  /** `chunk_size`. */
  size: number | null;
  overlap: number | null;
  autorun: boolean;
  /** What in the link was not usable, in words. The values themselves are not repeated. */
  problems: string[];
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** `/visualizer?documentId=&method=&size=&overlap=&autorun=1`. Nothing in it is trusted. */
export function parseVisualizerParams(
  search: { get(name: string): string | null },
  methods: readonly string[],
): VisualizerParams {
  const problems: string[] = [];
  const read = <T>(
    name: string,
    parse: (raw: string) => T | null,
    problem: string,
  ): T | null => {
    const raw = search.get(name);
    if (raw === null || raw === "") return null;
    const value = parse(raw);
    if (value === null) problems.push(problem);
    return value;
  };
  const number = (low: number, high: number) => (raw: string) => {
    const value = /^\d{1,6}$/.test(raw) ? Number(raw) : null;
    return value !== null && value >= low && value <= high ? value : null;
  };
  return {
    documentId: read(
      "documentId",
      (raw) => (UUID.test(raw) ? raw : null),
      "The link's document id is not valid. Choose a document.",
    ),
    method: read(
      "method",
      (raw) => (methods.includes(raw) ? raw : null),
      "The link's method is not a chunking method; it is ignored.",
    ),
    size: read(
      "size",
      number(MIN_SIZE, MAX_SIZE),
      `The link's size is not a whole number from ${MIN_SIZE} to ${MAX_SIZE}; it is ignored.`,
    ),
    overlap: read(
      "overlap",
      number(0, MAX_SIZE / 2),
      `The link's overlap is not a whole number from 0 to ${MAX_SIZE / 2}; it is ignored.`,
    ),
    autorun: search.get("autorun") === "1",
    problems,
  };
}

/** The visualizer's address. Never holds document text. */
export function visualizerUrl(values: {
  documentId: string;
  method?: string | null;
  size?: number | null;
  overlap?: number | null;
  autorun?: boolean;
}): string {
  const query = new URLSearchParams({ documentId: values.documentId });
  if (values.method) query.set("method", values.method);
  if (values.size != null) query.set("size", String(values.size));
  if (values.overlap != null) query.set("overlap", String(values.overlap));
  if (values.autorun) query.set("autorun", "1");
  return `/visualizer?${query}`;
}
