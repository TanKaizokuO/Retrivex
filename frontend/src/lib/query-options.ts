/**
 * What a query may ask for, and the request body a form stands for. Pure and tied to no page, so
 * that other places which run queries can use it. A combination the API refuses cannot be built.
 */
import type {
  Augmentation,
  QueryRequest,
  RerankMethod,
  Vocabulary,
} from "@/lib/api/types";

/** Strategies that are an augmentation of their own: none can be added to them. */
export const AUGMENTED: Readonly<Record<string, Augmentation>> = {
  hyde: "hyde",
  multi_query: "multi_query",
  query_expansion: "expansion",
};

export const MAX_QUERY_CHARS = 2000;
export const DEFAULT_TOP_K = 5;
export const MAX_TOP_K = 20;
export const DEFAULT_ALPHA = 0.7;
export const DEFAULT_MMR_LAMBDA = 0.5;
/** Chunks a reranker is given to choose from, as the API's pipeline test does. */
export const RERANK_CANDIDATES = 20;

export interface Option<Value extends string = string> {
  value: Value;
  label: string;
  available: boolean;
  /** Why it cannot be chosen. */
  reason: string | null;
  needsModel: boolean;
}

/** Every strategy of the API's registry; the recommender's own names cannot be queried. */
export function strategyOptions(vocabulary: Vocabulary): Option[] {
  return (vocabulary.stages.retrieval ?? [])
    .filter((technique) => technique.origin === "registry")
    .map((technique) => ({
      value: technique.id,
      label: technique.label,
      available: technique.available,
      reason: technique.available ? null : technique.reason,
      needsModel: technique.needs_llm,
    }));
}

/** The rewrites that can be added to a strategy; each runs when its own strategy can. */
export function augmentationOptions(
  vocabulary: Vocabulary,
): Option<Augmentation>[] {
  return strategyOptions(vocabulary).flatMap((option) => {
    const augmentation = AUGMENTED[option.value];
    return augmentation ? [{ ...option, value: augmentation }] : [];
  });
}

export interface RerankOption extends Option {
  /** Orders without scoring: it must be given no more chunks than are kept. */
  reorders: boolean;
}

export function rerankOptions(
  methods: readonly RerankMethod[],
): RerankOption[] {
  return methods.map((method) => ({
    value: method.name,
    label: method.label,
    available: method.available,
    reason: method.available ? null : method.reason,
    needsModel: method.needs === "llm",
    reorders: method.score_kind === "none",
  }));
}

export interface QueryForm {
  query: string;
  /** A registry strategy id. */
  method: string;
  /** Left out when `method` is an augmentation itself. */
  augmentation: Augmentation | null;
  /** null when the field holds no number. */
  topK: number | null;
  /** Read only for `hybrid`. */
  alpha: number | null;
  /** Read only for `mmr`. */
  mmrLambda: number | null;
  rerank: { method: string; reorders: boolean } | null;
  /** Empty is every file of the project. */
  documentIds: readonly string[];
}

export interface QueryErrors {
  query?: string;
  topK?: string;
  alpha?: string;
  mmrLambda?: string;
}

/** A number from a text field, or null. */
export function toNumber(text: string): number | null {
  const value = text.trim() === "" ? Number.NaN : Number(text);
  return Number.isFinite(value) ? value : null;
}

const isShare = (value: number | null): value is number =>
  value !== null && value >= 0 && value <= 1;

/** What is wrong with the form. A blank question is not an error: it is simply not sent. */
export function queryErrors(form: QueryForm): QueryErrors {
  const errors: QueryErrors = {};
  // By code point, as the API counts.
  const length = Array.from(form.query.trim()).length;
  if (length > MAX_QUERY_CHARS) {
    errors.query = `Use at most ${MAX_QUERY_CHARS} characters (now ${length})`;
  }
  const { topK } = form;
  if (
    topK === null ||
    !Number.isInteger(topK) ||
    topK < 1 ||
    topK > MAX_TOP_K
  ) {
    errors.topK = `Use a whole number from 1 to ${MAX_TOP_K}`;
  }
  if (form.method === "hybrid" && !isShare(form.alpha)) {
    errors.alpha = "Use a number from 0 to 1";
  }
  if (form.method === "mmr" && !isShare(form.mmrLambda)) {
    errors.mmrLambda = "Use a number from 0 to 1";
  }
  return errors;
}

/** Only what was chosen; the API fills in every other default. */
export type QueryBody = Pick<QueryRequest, "query" | "method" | "top_k"> &
  Partial<QueryRequest>;

/** The body of `POST /projects/{id}/query`, or null when nothing may be sent. */
export function buildQuery(form: QueryForm): QueryBody | null {
  const query = form.query.trim();
  if (!query || Object.keys(queryErrors(form)).length > 0) return null;
  const topK = form.topK as number;
  const body: QueryBody = { query, method: form.method, top_k: topK };
  if (form.method === "hybrid") body.alpha = form.alpha as number;
  if (form.method === "mmr") body.mmr_lambda = form.mmrLambda as number;
  if (form.augmentation && !AUGMENTED[form.method]) {
    body.augmentation = form.augmentation;
  }
  if (form.rerank) {
    if (!form.rerank.reorders) {
      body.top_k = Math.max(RERANK_CANDIDATES, topK);
    }
    body.rerank = { method: form.rerank.method, parameters: {}, top_k: topK };
  }
  if (form.documentIds.length > 0) {
    body.filters = { document_ids: [...form.documentIds] };
  }
  return body;
}
