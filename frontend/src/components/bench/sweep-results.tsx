import { HitKChart } from "@/components/bench/hitk-chart";
import { ParetoChart } from "@/components/bench/pareto-chart";
import { Provenance } from "@/components/bench/provenance";
import { ResultsTable } from "@/components/bench/results-table";
import { EmptyState } from "@/components/states";
import type { BenchCell } from "@/lib/api/types";
import type { Source } from "@/lib/bench";

/** One sweep: its table, the cost and quality chart, and hit@k, each with its source. */
export function SweepResults({
  cells,
  provenance,
}: {
  cells: BenchCell[];
  provenance: Source;
}) {
  if (cells.length === 0) {
    return <EmptyState title="This sweep has no configurations" />;
  }
  return (
    <div className="flex min-w-0 flex-col gap-6">
      <div className="flex min-w-0 flex-col gap-2">
        <h3 className="font-semibold">All configurations</h3>
        <Provenance of={provenance} />
        <ResultsTable
          cells={cells}
          llmProvider={provenance.llm_provider}
          label={`Configurations, ${provenance.embedder}`}
        />
      </div>
      <div className="flex min-w-0 flex-col gap-2">
        <h3 className="font-semibold">Quality against cost</h3>
        <Provenance of={provenance} />
        <ParetoChart cells={cells} llmProvider={provenance.llm_provider} />
      </div>
      <div className="flex min-w-0 flex-col gap-2">
        <h3 className="font-semibold">Best configurations at each cut-off</h3>
        <Provenance of={provenance} />
        <HitKChart cells={cells} llmProvider={provenance.llm_provider} />
      </div>
    </div>
  );
}
