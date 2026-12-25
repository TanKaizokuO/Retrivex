"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { useStore } from "zustand";

import { useBuilder } from "@/components/builder/context";
import { contentOf, type Saved } from "@/components/builder/store";
import { isPipelineQuery } from "@/components/pipelines/queries";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { api, toApiError } from "@/lib/api/client";
import type { ApiError } from "@/lib/api/errors";
import type { components } from "@/lib/api/schema";

/** The server's message, with what it said about each part of a refused request. */
export function saveProblem(error: ApiError): string {
  const errors = (error.details as { errors?: { msg?: unknown }[] } | undefined)
    ?.errors;
  const lines = Array.isArray(errors)
    ? errors.flatMap((e) => (typeof e.msg === "string" ? e.msg : [])).slice(0, 3)
    : [];
  return lines.length > 0
    ? `${error.message}: ${[...new Set(lines)].join("; ")}`
    : error.message;
}

/** Saves what is on the canvas. "Saved" is only said after the server took it. */
export function useSavePipeline() {
  const { store } = useBuilder();
  const client = useQueryClient();
  return useMutation({
    meta: { silent: true },
    mutationFn: async (sent: Saved) => {
      const id = store.getState().pipelineId;
      const { data } = await api.PATCH("/api/v1/pipelines/{pipeline_id}", {
        params: { path: { pipeline_id: id } },
        body: sent as unknown as components["schemas"]["PipelineUpdate"],
      });
      return data!;
    },
    onSuccess: (pipeline, sent) => {
      store.getState().markSaved(sent, pipeline);
      client.setQueryData(
        [
          "get",
          "/api/v1/pipelines/{pipeline_id}",
          { params: { path: { pipeline_id: pipeline.id } } },
        ],
        pipeline,
      );
      return client.invalidateQueries({ predicate: isPipelineQuery });
    },
  });
}

export function SaveButton() {
  const { store } = useBuilder();
  const dirty = useStore(store, (s) => s.dirty);
  const save = useSavePipeline();
  const [asking, setAsking] = useState(false);

  const send = () => {
    setAsking(false);
    save.mutate(contentOf(store.getState()), {
      onSuccess: () => toast.success("Saved"),
      onError: (error) =>
        toast.error(`Not saved. ${saveProblem(toApiError(error))}`),
    });
  };
  const failed = save.isError && dirty ? toApiError(save.error) : null;

  return (
    <>
      <Button
        size="sm"
        variant="primary"
        loading={save.isPending}
        aria-disabled={!dirty || undefined}
        onClick={() => {
          const now = store.getState();
          if (!now.dirty || save.isPending) return;
          if (now.stale) setAsking(true);
          else send();
        }}
      >
        Save
      </Button>
      {failed && (
        <p dir="auto" className="min-w-0 text-13 wrap-anywhere text-danger">
          Not saved. {saveProblem(failed)}
        </p>
      )}
      <Dialog
        open={asking}
        onOpenChange={setAsking}
        title="Replace the version saved elsewhere?"
        description="This pipeline was changed elsewhere; saving replaces that version."
        size="sm"
        footer={
          <>
            <Button onClick={() => setAsking(false)}>Cancel</Button>
            <Button
              onClick={() => {
                setAsking(false);
                store.getState().takeServer();
              }}
            >
              Load the other version
            </Button>
            <Button variant="danger" onClick={send}>
              Replace it
            </Button>
          </>
        }
      >
        <p>Loading the other version drops your unsaved changes.</p>
      </Dialog>
    </>
  );
}
