/** The ZIP's file name: the pipeline's name in lower case, spaces as underscores. */
export function zipName(pipeline: string): string {
  const name = pipeline
    .toLowerCase()
    .replace(/\s+/g, "_")
    .replace(/[^a-z0-9_-]/g, "")
    .replace(/_{2,}/g, "_")
    .replace(/^[_-]+|[_-]+$/g, "")
    .slice(0, 80);
  return `${name || "pipeline"}.zip`;
}
