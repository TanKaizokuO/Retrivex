import { Card } from "@/components/ui/card";

const words = (key: string) => {
  const text = key.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
};

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

function show(value: unknown): string {
  if (value === null || value === undefined || value === "") {
    return "Not available";
  }
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (Array.isArray(value)) return value.map(show).join(", ") || "None";
  return String(value);
}

function Settings({ values }: { values: Record<string, unknown> }) {
  return (
    <dl className="flex min-w-0 flex-col gap-1">
      {Object.entries(values).map(([key, value]) =>
        isObject(value) ? (
          <div key={key} className="min-w-0">
            <dt className="text-muted">{words(key)}</dt>
            <dd className="border-l border-border pl-3">
              <Settings values={value} />
            </dd>
          </div>
        ) : (
          <div key={key} className="flex min-w-0 flex-wrap gap-x-2">
            <dt className="text-muted">{words(key)}</dt>
            <dd className="font-mono wrap-anywhere">{show(value)}</dd>
          </div>
        ),
      )}
    </dl>
  );
}

/** Everything the project has stored for chunking and embedding. */
export function CorpusConfig({
  config,
}: {
  config: Record<string, unknown>;
}) {
  return (
    <Card title="Corpus settings">
      {Object.keys(config).length === 0 ? (
        <p className="text-muted">
          No settings yet. A chunking run or a template saves them.
        </p>
      ) : (
        <div className="text-13">
          <Settings values={config} />
        </div>
      )}
    </Card>
  );
}
