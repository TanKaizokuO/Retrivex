"use client";

import {
  useIsMutating,
  useMutation,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { useStore } from "zustand";

import { useBuilder } from "@/components/builder/context";
import {
  contentOf,
  type BuilderStore,
  type Saved,
} from "@/components/builder/store";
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

/** The id of the "Not saved" toast, which the next successful save closes. */
export const notSavedToast = (id: string) => `not-saved-${id}`;

/** The server holds another version than the request named: nothing was saved or started. */
export function isVersionChanged(error: unknown): boolean {
  const details = toApiError(error).details as { reason?: string } | null;
  return details?.reason === "version_changed";
}

const pipelineKey = (id: string) => [
  "get",
  "/api/v1/pipelines/{pipeline_id}",
  { params: { path: { pipeline_id: id } } },
];

/** Reads the stored pipeline now, for the builder to say what changed. */
export async function reloadPipeline(client: QueryClient, store: BuilderStore) {
  const id = store.getState().pipelineId;
  try {
    const { data } = await api.GET("/api/v1/pipelines/{pipeline_id}", {
      params: { path: { pipeline_id: id } },
    });
    store.getState().syncServer(data!);
    client.setQueryData(pipelineKey(id), data);
  } catch {
    void client.invalidateQueries({ queryKey: pipelineKey(id) });
  }
}

export interface Save {
  sent: Saved;
  /** The version the user was shown and chose to replace; else the one the builder holds. */
  over?: number;
}

/**
 * Saves what is on the canvas. "Saved" is only said after the server took it. Every place that
 * saves shares one state: saves go one after the other, so that each names the version the one
 * before it made, and the last failure is in the store.
 */
export function useSavePipeline() {
  const { store } = useBuilder();
  const client = useQueryClient();
  const id = store.getState().pipelineId;
  const mutationKey = ["save-pipeline", id];
  const saving = useIsMutating({ mutationKey }) > 0;
  const mutation = useMutation({
    meta: { silent: true },
    mutationKey,
    scope: { id: mutationKey.join(":") },
    mutationFn: async ({ sent, over }: Save) => {
      const expected = over ?? store.getState().version;
      const content = store.getState().noteSent(sent);
      const { data } = await api.PATCH("/api/v1/pipelines/{pipeline_id}", {
        params: { path: { pipeline_id: id } },
        body: {
          ...(content as unknown as components["schemas"]["PipelineUpdate"]),
          expected_version: expected,
        },
      });
      return data!;
    },
    onError: async (error) => {
      store.getState().saveFailed(error);
      if (isVersionChanged(error)) await reloadPipeline(client, store);
    },
    onSuccess: (pipeline, { sent }) => {
      store.getState().markSaved(sent, pipeline);
      toast.dismiss(notSavedToast(id));
      // The page may have been left, with a warning, while this was under way.
      if (!store.getState().dirty) toast.dismiss(`unsaved-${id}`);
      client.setQueryData(pipelineKey(id), pipeline);
      return client.invalidateQueries({ predicate: isPipelineQuery });
    },
  });
  return { ...mutation, saving };
}

export function SaveButton() {
  const { store } = useBuilder();
  const dirty = useStore(store, (s) => s.dirty);
  const saveError = useStore(store, (s) => s.saveError);
  const save = useSavePipeline();
  const id = useStore(store, (s) => s.pipelineId);
  /** The question about a version saved elsewhere, with the version it was asked about. */
  const [asking, setAsking] = useState<{ version?: number } | null>(null);

  const send = (over?: number) => {
    setAsking(null);
    save.mutate(
      { sent: contentOf(store.getState()), over },
      {
        onSuccess: () => toast.success("Saved"),
        onError: (error) =>
          toast.error(`Not saved. ${saveProblem(toApiError(error))}`, {
            id: notSavedToast(id),
          }),
      },
    );
  };
  const failed = saveError && dirty ? toApiError(saveError) : null;

  return (
    <>
      <Button
        size="sm"
        variant="primary"
        loading={save.saving}
        aria-disabled={!dirty || undefined}
        onClick={() => {
          const now = store.getState();
          if (!now.dirty || save.saving) return;
          if (now.stale) setAsking({ version: now.otherVersion });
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
        open={asking !== null}
        onOpenChange={(open) => !open && setAsking(null)}
        title="Replace the version saved elsewhere?"
        description={`This pipeline was changed elsewhere${
          asking?.version === undefined ? "" : ` (version ${asking.version})`
        }; saving replaces that version.`}
        size="sm"
        footer={
          <>
            <Button onClick={() => setAsking(null)}>Cancel</Button>
            <Button
              onClick={() => {
                setAsking(null);
                store.getState().takeServer();
              }}
            >
              Load the other version
            </Button>
            <Button variant="danger" onClick={() => send(asking?.version)}>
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
