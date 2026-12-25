"use client";

import { Fragment } from "react";

import { Facts, labelOf, spaced } from "@/components/project/facts";
import { ScoreBar } from "@/components/score-bar";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { $api } from "@/lib/api/client";
import type {
  PipelineChoices,
  ProjectDetail,
  RecommendChoice,
  Recommendation,
  Vocabulary,
} from "@/lib/api/types";
import { BUILDER_READY } from "@/lib/features";
import { formatUsd } from "@/lib/format";
import { graphFromChoices } from "@/lib/pipeline-graph";
import { pipelineName, useCreatePipeline } from "@/lib/use-create-pipeline";

const STAGES = ["chunking", "embedding", "retrieval", "reranking"] as const;
type StageName = (typeof STAGES)[number];

const STAGE_TITLES: Record<StageName, string> = {
  chunking: "Chunking",
  embedding: "Embedding",
  retrieval: "Retrieval",
  reranking: "Reranking",
};

const AUGMENTATION_LABELS: Record<string, string> = {
  hyde: "hyde",
  multi_query: "multi_query",
  expansion: "query_expansion",
};

/** The choices as a line of steps, left to right on a wide screen. */
function Diagram({
  project,
  choices,
  vocabulary,
}: {
  project: ProjectDetail;
  choices: PipelineChoices;
  vocabulary: Vocabulary | undefined;
}) {
  const { chunking, retrieval, reranking, embedding_model } = choices;
  const rewrite = retrieval.augmentation;
  const nodes: [string, string, string | null][] = [
    [
      "Your data",
      `${project.total_files} file${project.total_files === 1 ? "" : "s"}`,
      null,
    ],
    [
      "Chunking",
      labelOf(vocabulary, "chunking", chunking.method),
      `${chunking.chunk_size} characters, overlap ${chunking.overlap}`,
    ],
    [
      "Embedding",
      vocabulary?.stages.embedding?.find((t) => t.id === embedding_model)
        ?.label ?? embedding_model,
      null,
    ],
    [
      "Retrieval",
      labelOf(vocabulary, "retrieval", retrieval.strategy),
      rewrite
        ? `with ${labelOf(vocabulary, "retrieval", AUGMENTATION_LABELS[rewrite] ?? rewrite)}`
        : null,
    ],
    [
      "Reranking",
      reranking ? labelOf(vocabulary, "reranking", reranking.method) : "None",
      null,
    ],
    ["RAG ready", "Answers from your data", null],
  ];
  return (
    <ol
      aria-label="Recommended pipeline steps"
      className="flex min-w-0 flex-col items-stretch gap-1 lg:flex-row"
    >
      {nodes.map(([stage, name, detail], index) => (
        <Fragment key={stage}>
          {index > 0 ? (
            <li aria-hidden className="self-center text-muted max-lg:rotate-90">
              →
            </li>
          ) : null}
          <li className="min-w-0 rounded-md border border-border-strong p-2 text-center lg:flex-1">
            <p className="text-xs text-muted">{stage}</p>
            <p className="font-medium wrap-anywhere">{name}</p>
            {detail ? (
              <p className="text-xs wrap-anywhere text-muted">{detail}</p>
            ) : null}
          </li>
        </Fragment>
      ))}
    </ol>
  );
}

function Technique({
  choice,
  stage,
  vocabulary,
  role,
}: {
  choice: RecommendChoice;
  stage: StageName;
  vocabulary: Vocabulary | undefined;
  role: string;
}) {
  const label = (id: string) => labelOf(vocabulary, stage, id);
  // "<stage>:<id>", or an id of the same stage.
  const target = choice.executes_as;
  const [other, id] = target?.includes(":")
    ? target.split(":", 2)
    : [stage, target];
  const runsAs =
    id && !(other === stage && id === choice.id)
      ? `${labelOf(vocabulary, other, id)}${other === stage ? "" : ` (${other})`}`
      : null;
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <p className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="min-w-0 wrap-anywhere">
          <span className="text-muted">{role}: </span>
          <span className="font-medium">{choice.label}</span>
        </span>
        <ScoreBar value={choice.confidence} />
      </p>
      {choice.fallback_from ? (
        <p className="text-warn wrap-anywhere">
          Substituted for {label(choice.fallback_from)}, which is not available
          here.
        </p>
      ) : null}
      {runsAs ? (
        <p className="wrap-anywhere text-muted">Runs as {runsAs}.</p>
      ) : null}
      {choice.reasons.length > 0 ? (
        <ul className="list-disc pl-5 text-muted">
          {choice.reasons.map((reason, index) => (
            <li key={index} className="wrap-anywhere">
              {reason}
            </li>
          ))}
        </ul>
      ) : null}
      {choice.cost_note ? (
        <p className="wrap-anywhere text-muted">{choice.cost_note}</p>
      ) : null}
    </div>
  );
}

function Stages({
  recommendation,
  vocabulary,
}: {
  recommendation: Recommendation;
  vocabulary: Vocabulary | undefined;
}) {
  const { stages, confidence } = recommendation;
  return (
    <div className="grid min-w-0 gap-3 md:grid-cols-2">
      {STAGES.map((name) => {
        const stage = stages[name];
        return (
          <section
            key={name}
            aria-label={`${STAGE_TITLES[name]} recommendation`}
            className="flex min-w-0 flex-col gap-2 rounded-md border border-border p-3"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="font-semibold">{STAGE_TITLES[name]}</h3>
              <div className="flex items-center gap-2">
                <span className="text-xs text-muted">Stage confidence</span>
                <ScoreBar value={confidence.per_stage[name]} />
              </div>
            </div>
            <Technique
              choice={stage.primary}
              stage={name}
              vocabulary={vocabulary}
              role="Choice"
            />
            {stage.augmentations.map((choice) => (
              <Technique
                key={choice.id}
                choice={choice}
                stage={name}
                vocabulary={vocabulary}
                role="Addition"
              />
            ))}
            {stage.warnings?.map((warning, index) => (
              <p key={index} className="wrap-anywhere text-warn">
                {warning}
              </p>
            ))}
          </section>
        );
      })}
    </div>
  );
}

/** Where these choices landed on the benchmark grid. In-sample, so always with its note. */
export function Measured({
  measured,
}: {
  measured: NonNullable<Recommendation["measured"]>;
}) {
  return (
    <section
      aria-label="Benchmark measurement"
      className="flex min-w-0 flex-col gap-1 rounded-md bg-sunken p-3"
    >
      <h3 className="font-semibold">Measured on the benchmark grid</h3>
      <p className="wrap-anywhere">
        Rank {measured.rank} of {measured.cells} configurations by{" "}
        {measured.metric}. Regret {measured.regret.toFixed(3)}: the highest
        score in the grid minus the score of this one.
        {measured.tied_cells > 0
          ? ` ${measured.tied_cells} other configurations have the same score.`
          : ""}
      </p>
      <p className="wrap-anywhere">
        Measured configuration:{" "}
        <span className="font-mono">{measured.measured_config}</span>
      </p>
      <p className="wrap-anywhere">{measured.note}</p>
      <p className="wrap-anywhere">
        It does not show that these settings do better than the default
        configuration.
      </p>
    </section>
  );
}

function Estimates({ estimates }: { estimates: Recommendation["estimates"] }) {
  return (
    <section aria-label="Estimates" className="flex min-w-0 flex-col gap-1">
      <h3 className="font-semibold">Estimates, not measurements</h3>
      <Facts
        items={[
          ["Latency per query", estimates.latency_text],
          ["Cost per query", formatUsd(estimates.cost_per_query_usd)],
          ["Cost to index", formatUsd(estimates.ingestion_cost_usd)],
          [
            "Chunks",
            estimates.estimated_chunks?.toLocaleString("en-US") ??
              "Not available",
          ],
        ]}
      />
      {estimates.prices_verified ? null : (
        <p className="text-muted">Prices are not verified.</p>
      )}
      {estimates.error ? (
        <p className="wrap-anywhere text-warn">{estimates.error}</p>
      ) : null}
      <p className="wrap-anywhere text-muted">{estimates.basis}</p>
    </section>
  );
}

function WhyNot({
  items,
  vocabulary,
}: {
  items: Recommendation["why_not"];
  vocabulary: Vocabulary | undefined;
}) {
  if (items.length === 0) return null;
  const stages = [...new Set(items.map((item) => item.stage))];
  return (
    <details>
      <summary className="min-h-6 cursor-pointer font-medium">
        Why not the others ({items.length})
      </summary>
      <div className="mt-2 flex min-w-0 flex-col gap-3">
        {stages.map((stage) => (
          <div key={stage} className="min-w-0">
            <h4 className="font-medium">
              {STAGE_TITLES[stage as StageName] ?? spaced(stage)}
            </h4>
            <ul className="flex list-disc flex-col gap-1 pl-5">
              {items
                .filter((item) => item.stage === stage)
                .map((item) => (
                  <li key={item.technique} className="wrap-anywhere">
                    <span className="font-medium">
                      {labelOf(vocabulary, stage, item.technique)}
                    </span>
                    {item.available ? "" : " (unavailable)"}
                    <span className="text-muted">: {item.reason}</span>
                  </li>
                ))}
            </ul>
          </div>
        ))}
      </div>
    </details>
  );
}

function BuildButton({
  project,
  choices,
}: {
  project: ProjectDetail;
  choices: PipelineChoices;
}) {
  const pipeline = useCreatePipeline();
  return (
    <Button
      variant="primary"
      className="self-start"
      loading={pipeline.isPending}
      onClick={() =>
        pipeline.create({
          name: pipelineName(project.name),
          projectId: project.id,
          graph: graphFromChoices(choices, { kind: "recommendation" }),
        })
      }
    >
      Build this pipeline
    </Button>
  );
}

function Body({
  project,
  archived,
}: {
  project: ProjectDetail;
  archived: boolean;
}) {
  const vocabulary = $api.useQuery(
    "get",
    "/api/v1/vocabulary",
    {},
    { staleTime: Infinity },
  ).data;
  const analysis = project.analysis_result;
  if (!analysis?.recommendation) {
    return (
      <p className="text-muted">
        {project.analysis_outdated
          ? "The stored analysis was made by an older version and cannot be shown. Analyse the project again."
          : "No recommendation yet. Analyse the project to get one."}
      </p>
    );
  }
  const { recommendation, choices } = analysis;
  if (recommendation.status === "failed") {
    return (
      <p role="alert" className="wrap-anywhere text-danger">
        The analysis could not make a recommendation: {recommendation.error}
      </p>
    );
  }
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <p className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span>
          From{" "}
          {recommendation.provider === "rule_based"
            ? "rules"
            : recommendation.provider}
          , for priority <strong>{recommendation.priority}</strong> and budget{" "}
          <strong>{recommendation.budget}</strong>.
        </span>
        <span className="flex items-center gap-2">
          <span className="text-muted">Overall confidence</span>
          <ScoreBar value={recommendation.confidence.overall} />
        </span>
      </p>
      {recommendation.warnings.map((warning, index) => (
        <p key={index} className="wrap-anywhere text-warn">
          {warning}
        </p>
      ))}
      {choices ? (
        <Diagram project={project} choices={choices} vocabulary={vocabulary} />
      ) : (
        <p className="text-muted">
          This analysis has no runnable settings. Analyse the project again to
          get them.
        </p>
      )}
      {choices && BUILDER_READY && !archived ? (
        <BuildButton project={project} choices={choices} />
      ) : null}
      <Stages recommendation={recommendation} vocabulary={vocabulary} />
      <details>
        <summary className="min-h-6 cursor-pointer font-medium">
          What confidence means
        </summary>
        <p className="text-muted">
          It is how firmly a rule applies, not a measure of accuracy.
        </p>
        <ul className="list-disc pl-5 text-muted">
          {recommendation.confidence.scale.points.map((point) => (
            <li key={point.value} className="wrap-anywhere">
              <span className="font-mono">{point.value.toFixed(2)}</span>:{" "}
              {point.meaning}
            </li>
          ))}
        </ul>
      </details>
      {recommendation.measured ? (
        <Measured measured={recommendation.measured} />
      ) : null}
      <Estimates estimates={recommendation.estimates} />
      <WhyNot items={recommendation.why_not} vocabulary={vocabulary} />
    </div>
  );
}

/** What the rules recommend for the project's documents, from its stored analysis. */
export function RecommendationView({
  project,
  archived,
}: {
  project: ProjectDetail;
  archived: boolean;
}) {
  return (
    <Card title="Recommendation">
      <div className="text-13">
        <Body project={project} archived={archived} />
      </div>
    </Card>
  );
}
