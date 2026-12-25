import type { Query } from "@tanstack/react-query";

/** The list and every stored pipeline (keys are `[method, path, init]`). */
export function isPipelineQuery(query: Query): boolean {
  const path = query.queryKey[1];
  return typeof path === "string" && path.startsWith("/api/v1/pipelines");
}
