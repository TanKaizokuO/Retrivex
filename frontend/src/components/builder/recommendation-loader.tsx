"use client";

import { Lightbulb } from "lucide-react";
import { useState } from "react";
import { useStore } from "zustand";

import { ApplyDialog } from "@/components/builder/apply-dialog";
import { useBuilder } from "@/components/builder/context";
import { Button } from "@/components/ui/button";
import { $api } from "@/lib/api/client";
import {
  recommendationName,
  recommendationToGraph,
} from "@/lib/recommendation-graph";

/**
 * "Load recommendation", offered when the project's stored analysis has one. Nothing on the project
 * changes.
 */
export function RecommendationLoader() {
  const { store, vocabulary } = useBuilder();
  const projectId = useStore(store, (s) => s.projectId);
  const [open, setOpen] = useState(false);
  const project = $api.useQuery(
    "get",
    "/api/v1/projects/{project_id}",
    { params: { path: { project_id: projectId ?? "" } } },
    { enabled: projectId !== null },
  );
  if (projectId === null) return null;
  if (!project.data) {
    return project.isError ? (
      <Button size="sm" onClick={() => void project.refetch()}>
        Recommendation not loaded. Retry
      </Button>
    ) : null;
  }
  const analysis = project.data.analysis_result;
  const recommendation = analysis?.recommendation;
  if (!recommendation || recommendation.status !== "ok" || !analysis.choices) {
    return null;
  }

  const applying = {
    recommendation,
    ...recommendationToGraph(
      { ...recommendation, choices: analysis.choices },
      vocabulary,
      { origin: { kind: "recommendation" } },
    ),
    name: recommendationName(recommendation, "recommendation"),
  };
  return (
    <>
      <Button size="sm" onClick={() => setOpen(true)}>
        <Lightbulb aria-hidden className="size-4" />
        Load recommendation
      </Button>
      <ApplyDialog
        applying={applying}
        open={open}
        onOpenChange={setOpen}
        note={
          project.data.analysis_documents_changed
            ? "The documents changed since this analysis. Analyse the project again for a current recommendation."
            : null
        }
      />
    </>
  );
}
