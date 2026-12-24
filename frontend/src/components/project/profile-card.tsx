import { Facts, spaced, when } from "@/components/project/facts";
import { ProviderBadge } from "@/components/provider-badge";
import { Card } from "@/components/ui/card";
import { Table, Td, Th } from "@/components/ui/table";
import type { ContentProfile } from "@/lib/api/types";
import { formatPercent } from "@/lib/format";

const FLAGS = [
  ["has_formulas", "Formulas"],
  ["has_code", "Code"],
  ["has_tables", "Tables"],
  ["has_images_referenced", "References to images"],
  ["has_cross_references", "Cross-references"],
] as const;

const list = (values: readonly string[]) =>
  values.map(spaced).join(", ") || null;

function History({ entries }: { entries: ContentProfile["analysis_history"] }) {
  if (entries.length === 0) return null;
  return (
    <details>
      <summary className="min-h-6 cursor-pointer font-medium">
        History ({entries.length})
      </summary>
      <div className="mt-2">
        <Table aria-label="AI analysis history">
          <thead>
            <tr>
              <Th>When</Th>
              <Th>Profile</Th>
              <Th>Selection</Th>
              <Th>Model</Th>
              <Th>Priority</Th>
              <Th>Budget</Th>
              <Th numeric>Confidence</Th>
            </tr>
          </thead>
          <tbody>
            {[...entries].reverse().map((entry, index) => (
              <tr key={index}>
                <Td className="whitespace-nowrap">{when(entry.analyzed_at)}</Td>
                <Td>{entry.profile_source === "llm" ? "Model" : "Rules"}</Td>
                <Td>{entry.selection_source === "llm" ? "Model" : "Rules"}</Td>
                <Td className="font-mono whitespace-nowrap">
                  {entry.model ?? "Not available"}
                </Td>
                <Td>{entry.priority}</Td>
                <Td>{entry.budget}</Td>
                <Td numeric>{formatPercent(entry.overall_confidence)}</Td>
              </tr>
            ))}
          </tbody>
        </Table>
      </div>
    </details>
  );
}

/** What the last AI analysis found the documents to be. */
export function ProfileCard({ profile }: { profile: ContentProfile }) {
  const last = profile.analysis_history.at(-1);
  const flags = FLAGS.filter(([key]) => profile[key]).map(([, label]) => label);
  return (
    <Card title="Content profile">
      <div className="flex min-w-0 flex-col gap-3 text-13">
        <p className="flex flex-wrap items-center gap-2 wrap-anywhere">
          {profile.source === "fallback" ? (
            <span className="font-medium text-warn">
              The model gave no usable profile, so this one comes from the
              rules.
            </span>
          ) : (
            <span>Profile written by the model.</span>
          )}
          {last ? (
            <span className="text-muted">
              Last AI analysis: {when(last.analyzed_at)}
              {last.model ? `, model ${last.model}` : ""}
            </span>
          ) : null}
          {last?.provider ? <ProviderBadge provider={last.provider} /> : null}
        </p>
        {profile.reasoning ? (
          <p className="wrap-anywhere whitespace-pre-wrap">
            {profile.reasoning}
          </p>
        ) : null}
        <Facts
          items={[
            ["Domain", spaced(profile.domain)],
            ["Structure", spaced(profile.structure_level)],
            ["Entity density", spaced(profile.entity_density)],
            ["Language complexity", spaced(profile.language_complexity)],
            ["Relationships", spaced(profile.relationship_type)],
            ["Content types", list(profile.content_types)],
            ["Likely questions", list(profile.expected_query_types)],
            ["Contains", flags.join(", ") || null],
          ]}
        />
        {profile.key_observations.length > 0 ? (
          <div className="min-w-0">
            <h3 className="font-medium">Observations</h3>
            <ul className="list-disc pl-5">
              {profile.key_observations.map((note, index) => (
                <li key={index} className="wrap-anywhere">
                  {note}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {profile.sample_queries.length > 0 ? (
          <div className="min-w-0">
            <h3 className="font-medium">Sample questions</h3>
            <ul className="list-disc pl-5">
              {profile.sample_queries.map((query, index) => (
                <li key={index} className="wrap-anywhere">
                  {query}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        <History entries={profile.analysis_history} />
      </div>
    </Card>
  );
}
