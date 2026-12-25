"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useStore } from "zustand";

import { useBuilder } from "@/components/builder/context";
import { checkedBody } from "@/components/builder/health-badge";
import { nodeTitles } from "@/components/builder/node-info";
import {
  isVersionChanged,
  reloadPipeline,
  saveProblem,
  useSavePipeline,
} from "@/components/builder/save-button";
import { contentOf, type Report } from "@/components/builder/store";
import { isPipelineQuery } from "@/components/pipelines/queries";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/field";
import { api, toApiError } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import { MAX_QUERY_CHARS } from "@/lib/query-options";
import { isRunning } from "@/lib/run-state";
import { useRunRecord } from "@/lib/use-pipeline-run";

/** Said when the server holds another version than the one shown here. */
const CHANGED =
  "This pipeline was changed elsewhere, so nothing was started. Check what is shown, then run again.";
const KEPT =
  "This pipeline was changed elsewhere, so nothing was started. Save it or load the other version first.";

interface Reason {
  text: string;
  node?: string | null;
}

/** A question and the button that checks, saves and starts a run with it. */
export function RunBar() {
  const { store, rules } = useBuilder();
  const client = useQueryClient();
  const save = useSavePipeline();
  const runId = useStore(store, (s) => s.runId);
  const record = useRunRecord();
  const [question, setQuestion] = useState("");
  const [starting, setStarting] = useState(false);
  const [reasons, setReasons] = useState<Reason[] | null>(null);
  /** The confirmation asked for, with the graph it was asked about. */
  const [confirming, setConfirming] = useState<{
    query: string;
    checked: string;
  } | null>(null);
  const active =
    runId !== null &&
    (record.data ? isRunning(record.data.status) : record.isPending);

  const refuse = (...list: (string | Reason)[]) =>
    setReasons(list.map((r) => (typeof r === "string" ? { text: r } : r)));

  const named = (issues: Report["errors"]): Reason[] => {
    const titles = nodeTitles(store.getState().nodes, rules);
    return issues.map((issue) => {
      const title = issue.node_id ? titles.get(issue.node_id) : undefined;
      return {
        text: title ? `${title}: ${issue.message}` : issue.message,
        node: title ? issue.node_id : null,
      };
    });
  };

  /** Saves what is here, then starts: a run uses the saved pipeline. */
  const launch = async (query: string) => {
    setStarting(true);
    try {
      // A copy may have arrived while the check or the confirmation was open.
      if (store.getState().stale) return refuse(KEPT);
      if (store.getState().dirty) {
        try {
          await save.mutateAsync({ sent: contentOf(store.getState()) });
        } catch (failure) {
          refuse(
            isVersionChanged(failure)
              ? KEPT
              : `Not saved. ${saveProblem(toApiError(failure))}`,
          );
          return;
        }
      }
      const { pipelineId, projectId, version } = store.getState();
      const { data } = await api.POST(
        "/api/v1/pipelines/{pipeline_id}/runs",
        {
          params: { path: { pipeline_id: pipelineId } },
          body: { query, project_id: projectId, expected_version: version },
        },
      );
      store.getState().showRun({}, {});
      store.getState().follow(data!.run_id);
      void client.invalidateQueries({ predicate: isPipelineQuery });
    } catch (failure) {
      const error = toApiError(failure);
      const details = (error.details ?? {}) as {
        reason?: string;
        id?: string;
        errors?: unknown;
      };
      if (isVersionChanged(failure)) {
        await reloadPipeline(client, store);
        refuse(store.getState().stale ? KEPT : CHANGED);
      } else if (details.reason === "run_active" && details.id) {
        store.getState().follow(details.id);
        refuse(
          "A run of this pipeline is already under way. It is shown below the canvas.",
        );
      } else if (details.reason === "invalid_pipeline") {
        refuse(...named(details.errors as Report["errors"]));
      } else {
        refuse(saveProblem(error));
      }
    } finally {
      setStarting(false);
    }
  };

  const start = async (query = question.trim()) => {
    const state = store.getState();
    if (state.projectId === null) {
      return refuse("Choose a project first, on the Source node.");
    }
    if (!query) return refuse("Type a question to run the pipeline with.");
    if (state.stale) return refuse(KEPT);
    setStarting(true);
    const checked = checkedBody(state);
    try {
      const { data } = await api.POST("/api/v1/pipelines/validate", {
        body: {
          ...JSON.parse(checked),
          for_run: true,
        } as components["schemas"]["ValidateRequest"],
      });
      // The answer, and a confirmation given on it, are only about the graph that was sent.
      if (checkedBody(store.getState()) !== checked) {
        setStarting(false);
        return start(query);
      }
      if (!data!.valid) refuse(...named(data!.errors));
      else if (
        data!.warnings.some((w) => w.code === "replaces_project_chunks")
      ) {
        setConfirming({ query, checked });
      } else {
        await launch(query);
        return;
      }
    } catch (error) {
      refuse(`The pipeline could not be checked. ${toApiError(error).message}`);
    }
    setStarting(false);
  };

  return (
    <>
      <form
        className="flex min-w-0 flex-1 basis-64 items-center gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (!starting && !active) void start();
        }}
      >
        <Input
          aria-label="Question"
          placeholder="Question to run with"
          dir="auto"
          maxLength={MAX_QUERY_CHARS}
          className="w-full"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
        />
        <Button type="submit" size="sm" loading={starting || active}>
          Run
        </Button>
      </form>
      <Dialog
        open={reasons !== null}
        onOpenChange={(open) => !open && setReasons(null)}
        title="Not run"
        size="sm"
        footer={<Button onClick={() => setReasons(null)}>Close</Button>}
      >
        <ul className="flex flex-col gap-1">
          {reasons?.map((reason, at) => (
            <li key={at} dir="auto" className="text-13 wrap-anywhere">
              {reason.node ? (
                <button
                  type="button"
                  className="w-full cursor-pointer rounded-sm px-1 text-left underline hover:bg-sunken"
                  onClick={() => {
                    store.getState().select(reason.node!);
                    setReasons(null);
                  }}
                >
                  {reason.text}
                </button>
              ) : (
                reason.text
              )}
            </li>
          ))}
        </ul>
      </Dialog>
      <ConfirmDialog
        open={confirming !== null}
        onOpenChange={(open) => !open && setConfirming(null)}
        title="Replace the project's chunks?"
        body="This replaces the project's stored chunks."
        confirmLabel="Run"
        onConfirm={async () => {
          const { query, checked } = confirming!;
          if (checkedBody(store.getState()) === checked) void launch(query);
          else void start(query);
        }}
      />
    </>
  );
}
