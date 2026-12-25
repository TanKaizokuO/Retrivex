/**
 * A recommendation as a pipeline graph, and what of it the graph does not do. Pure.
 *
 * The picks are those of the server's `recommend/choices.py` (a shared fixture holds the two
 * together), so the wizard, the loader and "Build this pipeline" make the same pipeline. Anything
 * else the recommendation names is listed as not applied, never dropped.
 */
import type {
  PipelineChoices,
  Recommendation,
  RecommendChoice,
  Vocabulary,
} from "@/lib/api/types";
import {
  graphFromChoices,
  type PipelineGraph,
  type PipelineOrigin,
} from "@/lib/pipeline-graph";

export interface NotApplied {
  name: string;
  reason: string;
}

type Stage = keyof Recommendation["stages"];

const STAGES: readonly Stage[] = [
  "chunking",
  "embedding",
  "retrieval",
  "reranking",
];

/** Recommender id to the query API's name of a question rewrite. */
const REWRITES: Record<string, "hyde" | "multi_query" | "expansion"> = {
  hyde: "hyde",
  multi_query: "multi_query",
  query_expansion: "expansion",
};

const text = (value: unknown): string | null =>
  typeof value === "string" && value !== "" ? value : null;

/** The id a choice runs as: what its parameters say, else its own. */
function runsAs(choice: RecommendChoice, key: string): string {
  return text(choice.params[key]) ?? choice.id;
}

export function choicesFrom(rec: Recommendation): PipelineChoices {
  const { chunking, retrieval, reranking, embedding } = rec.stages;
  const params = chunking.primary.params;
  const strategy = runsAs(retrieval.primary, "strategy");
  const rewrites = [
    ...Object.keys(REWRITES),
    ...Object.values(REWRITES),
  ] as string[];
  const augmentation = rewrites.includes(strategy)
    ? null
    : (retrieval.augmentations
        .map((a) => REWRITES[a.id])
        .find((name) => name !== undefined) ?? null);
  const method = runsAs(reranking.primary, "method");
  return {
    chunking: {
      method: runsAs(chunking.primary, "method"),
      chunk_size: params.chunk_size as number,
      overlap: params.overlap as number,
    },
    retrieval: { strategy, augmentation },
    reranking:
      method === "none"
        ? null
        : {
            method,
            parameters: {
              ...((reranking.primary.params.parameters as object) ?? {}),
            },
          },
    embedding_model: embedding.primary.id,
  };
}

function technique(vocabulary: Vocabulary, stage: string, id: string) {
  return vocabulary.stages[stage]?.find(
    (t) => t.id === id || t.aliases?.includes(id),
  );
}

function nameOf(vocabulary: Vocabulary, stage: string, id: string): string {
  return technique(vocabulary, stage, id)?.label ?? id.replaceAll("_", " ");
}

/** Why the pipeline cannot use this id now, or null. */
function problem(
  vocabulary: Vocabulary,
  stage: string,
  id: string,
): string | null {
  const found = technique(vocabulary, stage, id);
  if (!found) return "this server does not list it";
  if (found.available) return null;
  return found.reason ?? "it cannot run here";
}

const ONE_PER_NODE: Record<string, string> = {
  chunking: "the Chunker node runs one method",
  embedding: "the Embedder node uses one model",
  retrieval: "the Retriever node runs one strategy",
  reranking: "the Reranker node runs one method",
};

/** Why an addition is not in the graph, or null when the graph does it. */
function additionProblem(
  stage: Stage,
  addition: RecommendChoice,
  choices: PipelineChoices,
  vocabulary: Vocabulary,
): string | null {
  const target = addition.executes_as;
  const [other, id] = target?.includes(":")
    ? (target.split(":", 2) as [string, string])
    : [stage, target];
  const rewrite = REWRITES[addition.id];
  if (rewrite) {
    const { augmentation, strategy } = choices.retrieval;
    if (augmentation === rewrite || REWRITES[strategy] === rewrite) return null;
    return REWRITES[strategy]
      ? "the retrieval strategy rewrites the question itself"
      : "one question rewrite runs, and another one was picked";
  }
  if (!id) {
    return (
      technique(vocabulary, stage, addition.id)?.reason ??
      "it cannot run here"
    );
  }
  if (other === "chunking" && id === "contextual") {
    return choices.chunking.method === "contextual"
      ? null
      : "it changes how files are chunked: choose the contextual method on the Chunker node to use it";
  }
  if (other === "reranking" && !choices.reranking) {
    return "no reranker was picked: add a Reranker node to use it";
  }
  return ONE_PER_NODE[other] ?? ONE_PER_NODE[stage];
}

function notAppliedOf(
  rec: Recommendation,
  choices: PipelineChoices,
  vocabulary: Vocabulary,
): NotApplied[] {
  const list: NotApplied[] = [];
  for (const stage of STAGES) {
    const { primary, augmentations, skipped } = rec.stages[stage];
    const wanted = primary.fallback_from;
    if (wanted) {
      const why = skipped?.find((s) => s.id === wanted)?.reason;
      list.push({
        name: nameOf(vocabulary, stage, wanted),
        reason: `${why ?? "it cannot run here"}; ${primary.label} is used instead`,
      });
    }
    for (const addition of augmentations ?? []) {
      const reason = additionProblem(stage, addition, choices, vocabulary);
      if (reason) list.push({ name: addition.label, reason });
    }
    for (const entry of skipped ?? []) {
      if (entry.id === wanted) continue;
      list.push({
        name: nameOf(vocabulary, stage, entry.id),
        reason: entry.reason,
      });
    }
  }
  return list;
}

export function recommendationToGraph(
  rec: Recommendation,
  vocabulary: Vocabulary,
  {
    origin,
    choices = choicesFrom(rec),
  }: { origin: PipelineOrigin; choices?: PipelineChoices },
): { graph: PipelineGraph; notApplied: NotApplied[] } {
  const notApplied = notAppliedOf(rec, choices, vocabulary);
  const used = structuredClone(choices);
  /** True when the id can be used; else it is listed. */
  const usable = (stage: Stage, id: string) => {
    const reason = problem(vocabulary, stage, id);
    if (reason) {
      notApplied.push({ name: nameOf(vocabulary, stage, id), reason });
    }
    return !reason;
  };

  const chunking = usable("chunking", used.chunking.method);
  const embedding = usable("embedding", used.embedding_model);
  const retrieval = usable("retrieval", used.retrieval.strategy);
  const rewrite = used.retrieval.augmentation;
  if (rewrite) {
    const id = rewrite === "expansion" ? "query_expansion" : rewrite;
    if (!usable("retrieval", id)) used.retrieval.augmentation = null;
  }
  if (used.reranking && !usable("reranking", used.reranking.method)) {
    used.reranking = null;
  }

  const graph = graphFromChoices(used, origin);
  // What cannot be used is left to the node's default.
  for (const node of graph.nodes) {
    if (node.type === "chunker" && !chunking) node.config = {};
    if (node.type === "embedder" && !embedding) node.config = {};
    if (node.type === "retriever" && !retrieval) delete node.config.primary;
  }
  return { graph, notApplied };
}

const capitalise = (word: string) =>
  word.charAt(0).toUpperCase() + word.slice(1);

/** The pipeline's name: from the wizard with its priority, from the loader without. */
export function recommendationName(
  rec: Recommendation,
  kind: "wizard" | "recommendation",
): string {
  const docType = text(rec.inputs.doc_type);
  if (kind === "recommendation") {
    return `${docType ? capitalise(docType) : "AI"} RAG Pipeline`;
  }
  return `${capitalise(docType ?? "general")} Pipeline - ${rec.priority}`;
}
