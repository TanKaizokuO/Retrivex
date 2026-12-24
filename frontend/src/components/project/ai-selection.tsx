import { spaced } from "@/components/project/facts";
import { ProviderBadge } from "@/components/provider-badge";
import { ScoreBar } from "@/components/score-bar";
import { Card } from "@/components/ui/card";
import type { AiSelection, SelectedTechnique } from "@/lib/api/types";

const STAGES = [
  ["chunking", "Chunking"],
  ["embedding", "Embedding"],
  ["retrieval", "Retrieval"],
  ["reranking", "Reranking"],
] as const;

function Technique({ item }: { item: SelectedTechnique }) {
  return (
    <li className="flex min-w-0 flex-col gap-1">
      <p className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="min-w-0 wrap-anywhere">
          <span className="font-medium">{item.label}</span>
          {item.is_primary ? (
            <span className="text-muted"> (main choice)</span>
          ) : null}
        </span>
        <ScoreBar value={item.confidence} />
        <span className="text-xs text-muted">
          {item.source === "llm" ? "From the model" : "From the rules"}
        </span>
      </p>
      {item.reasoning ? (
        <p className="wrap-anywhere text-muted">{item.reasoning}</p>
      ) : null}
    </li>
  );
}

/**
 * The techniques an AI analysis chose. `current` is the fingerprint of the stored rule analysis:
 * a selection made for other documents is shown as outdated.
 */
export function AiSelectionView({
  selection,
  current,
}: {
  selection: AiSelection;
  current: string | null;
}) {
  const stale =
    selection.corpus_fingerprint !== null &&
    current !== null &&
    selection.corpus_fingerprint !== current;
  return (
    <Card title="AI selection">
      <div className="flex min-w-0 flex-col gap-3 text-13">
        <p className="flex flex-wrap items-center gap-2">
          {selection.source === "llm" ? (
            <span>Chosen by the model.</span>
          ) : (
            <span className="font-medium text-warn">
              The model gave no usable answer, so the rules filled in.
            </span>
          )}
          {selection.provider ? (
            <ProviderBadge provider={selection.provider} />
          ) : null}
          {selection.model ? (
            <span className="font-mono text-muted">{selection.model}</span>
          ) : null}
          {selection.priority && selection.budget ? (
            <span className="text-muted">
              For priority {selection.priority} and budget {selection.budget}.
            </span>
          ) : null}
        </p>
        {selection.error ? (
          <p className="wrap-anywhere text-warn">{selection.error}</p>
        ) : null}
        {stale ? (
          <p className="text-warn">
            The documents changed after this selection was made. Run the AI
            analysis again.
          </p>
        ) : null}
        <p className="flex items-center gap-2">
          <span className="text-muted">Overall confidence</span>
          <ScoreBar value={selection.overall_confidence} />
        </p>
        <div className="grid min-w-0 gap-3 md:grid-cols-2">
          {STAGES.map(([name, title]) => (
            <section
              key={name}
              aria-label={`${title} selection`}
              className="flex min-w-0 flex-col gap-2 rounded-md border border-border p-3"
            >
              <h3 className="font-semibold">{title}</h3>
              {selection.stages[name].length === 0 ? (
                <p className="text-muted">Nothing chosen.</p>
              ) : (
                <ul className="flex min-w-0 flex-col gap-2">
                  {selection.stages[name].map((item) => (
                    <Technique key={item.id} item={item} />
                  ))}
                </ul>
              )}
            </section>
          ))}
        </div>
        {selection.rejected.length +
          selection.adjustments.length +
          selection.why_not.length >
        0 ? (
          <details>
            <summary className="min-h-6 cursor-pointer font-medium">
              What was left out or changed
            </summary>
            <ul className="mt-2 list-disc pl-5">
              {selection.adjustments.map((text, index) => (
                <li key={index} className="wrap-anywhere">
                  {text}
                </li>
              ))}
              {selection.rejected.map((item, index) => (
                <li key={index} className="wrap-anywhere">
                  Rejected {spaced(item.stage)} {item.name}: {item.reason}
                </li>
              ))}
              {selection.why_not.map((item, index) => (
                <li key={index} className="wrap-anywhere">
                  Not chosen, {spaced(item.stage)} {item.technique}:{" "}
                  {item.reason}
                </li>
              ))}
            </ul>
          </details>
        ) : null}
      </div>
    </Card>
  );
}
