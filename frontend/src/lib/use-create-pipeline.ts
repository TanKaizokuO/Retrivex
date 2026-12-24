"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";

import { $api } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import type { PipelineGraph } from "@/lib/pipeline-graph";

/** The API's limit for a pipeline's name. */
const NAME_MAX = 255;

/** "<project name> pipeline", cut so that the API accepts it. */
export function pipelineName(projectName: string): string {
  const tail = " pipeline";
  // By code point, so that a cut never leaves half of a character.
  const head = Array.from(projectName).slice(0, NAME_MAX - tail.length);
  return head.join("") + tail;
}

export interface NewPipeline {
  name: string;
  projectId?: string | null;
  graph: PipelineGraph;
}

/**
 * Saves a graph as a pipeline draft on the server and opens it. Nothing is kept in the browser.
 * A failure is a toast; after the page is left, nothing is opened.
 */
export function useCreatePipeline() {
  const router = useRouter();
  const client = useQueryClient();
  const mutation = $api.useMutation("post", "/api/v1/pipelines", {
    onSuccess: () =>
      client.invalidateQueries({
        predicate: (query) =>
          String(query.queryKey[1]).startsWith("/api/v1/pipelines"),
      }),
  });
  return {
    create({ name, projectId = null, graph }: NewPipeline) {
      if (mutation.isPending) return;
      // The contract requires every config field; the API fills in the ones left out.
      const body = {
        name,
        project_id: projectId,
        ...graph,
      } as components["schemas"]["PipelineCreate"];
      mutation.mutate(
        { body },
        { onSuccess: (pipeline) => router.push(`/pipelines/${pipeline.id}`) },
      );
    },
    isPending: mutation.isPending,
  };
}
