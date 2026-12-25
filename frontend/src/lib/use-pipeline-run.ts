"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useEffectEvent } from "react";
import { useStore } from "zustand";

import { useBuilder } from "@/components/builder/context";
import { nodeTitles } from "@/components/builder/node-info";
import { $api } from "@/lib/api/client";
import { isRunning, mapNodeStates } from "@/lib/run-state";
import { useJobEvents } from "@/lib/sse";

/** How often the record of a run under way is read, besides on each event of its job. */
export const RECORD_MS = 2000;

/** The record of the run the builder follows. Asked from several places, read once. */
export function useRunRecord() {
  const { store } = useBuilder();
  const pipelineId = useStore(store, (s) => s.pipelineId);
  const runId = useStore(store, (s) => s.runId);
  return $api.useQuery(
    "get",
    "/api/v1/pipelines/{pipeline_id}/runs/{run_id}",
    {
      params: { path: { pipeline_id: pipelineId, run_id: runId ?? "" } },
    },
    {
      enabled: runId !== null,
      refetchInterval: (query) =>
        isRunning(query.state.data?.status) ? RECORD_MS : false,
    },
  );
}

/**
 * Follows the run and puts what it says on the nodes. Used once per builder. A run found under
 * way when the page opens, after a reload say, is followed again.
 */
export function usePipelineRun() {
  const { store, rules } = useBuilder();
  const client = useQueryClient();
  const pipelineId = useStore(store, (s) => s.pipelineId);
  const nodeIds = useStore(store, (s) => s.nodes.map((n) => n.id).join("\n"));
  const unmapped = useStore(store, (s) => s.unmappedRun);
  const replaced = useStore(store, (s) => s.replaced);

  const latest = $api.useQuery(
    "get",
    "/api/v1/pipelines/{pipeline_id}/runs",
    {
      params: { path: { pipeline_id: pipelineId }, query: { per_page: 1 } },
    },
  );
  const found = latest.data?.items[0];
  const open = found && isRunning(found.status) ? found.id : null;
  useEffect(() => {
    if (open && store.getState().runId === null) store.getState().follow(open);
  }, [store, open]);

  const record = useRunRecord();
  const run = record.data;
  const jobId = run && isRunning(run.status) ? run.job_id : null;
  const refetch = useEffectEvent(() => void record.refetch());
  const job = useJobEvents(jobId, {
    onDone: () => void record.refetch(),
  });
  // A run may have stored chunks of the project. Read off the record, not the job: a short run
  // can be over before its job is ever followed.
  const ended = run && !isRunning(run.status) ? run.id : null;
  useEffect(() => {
    if (!ended) return;
    void client.invalidateQueries({
      predicate: (query) =>
        /^\/api\/v1\/(projects|documents)/.test(String(query.queryKey[1])),
    });
  }, [client, ended]);
  const { progress, message } = job;
  useEffect(() => {
    if (jobId) refetch();
  }, [jobId, progress, message]);

  useEffect(() => {
    if (!run) return;
    const state = store.getState();
    const version = run.version ?? undefined;
    if (unmapped === run.id) return state.showRun({}, {}, version);
    state.showRun(
      mapNodeStates(
        run,
        nodeIds.split("\n"),
        nodeTitles(state.nodes, rules),
      ),
      Object.fromEntries(
        Object.entries(run.node_states).flatMap(([id, node]) =>
          node.output ? [[id, node.output]] : [],
        ),
      ),
      version,
    );
  }, [store, rules, run, nodeIds, unmapped, replaced]);

  return { record, job };
}
