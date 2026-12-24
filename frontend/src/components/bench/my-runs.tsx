"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { RunDialog } from "@/components/bench/run-dialog";
import { SweepResults } from "@/components/bench/sweep-results";
import { JobProgress } from "@/components/job-progress";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  NotFoundState,
} from "@/components/states";
import { StatusBadge } from "@/components/status-badge";
import { Button, LinkButton } from "@/components/ui/button";
import { Field, Select } from "@/components/ui/field";
import { Table, Td, Th } from "@/components/ui/table";
import { $api, toApiError } from "@/lib/api/client";
import { readRunResults } from "@/lib/bench";
import { projectsCut } from "@/lib/projects";

const LIST = "/api/v1/projects/{project_id}/benchmarks";
const DETAIL = "/api/v1/benchmarks/{benchmark_id}";
const ANONYMOUS = { meta: { anonymous: true } };
const REFRESH_MS = 3000;

function isUnfinished(run: { status: string }): boolean {
  return run.status === "pending" || run.status === "running";
}

function RunDetail({ id }: { id: string }) {
  const client = useQueryClient();
  const query = $api.useQuery(
    "get",
    DETAIL,
    { params: { path: { benchmark_id: id } } },
    ANONYMOUS,
  );
  const refresh = () => {
    void client.invalidateQueries({ queryKey: ["get", DETAIL] });
    void client.invalidateQueries({ queryKey: ["get", LIST] });
  };

  if (!query.data) {
    if (!query.isError) return <LoadingState label="Loading the run" />;
    if (toApiError(query.error).status === 404) {
      return (
        <NotFoundState
          what="Benchmark"
          href="/benchmarks"
          linkLabel="Go to benchmarks"
        />
      );
    }
    return <ErrorState error={query.error} onRetry={() => query.refetch()} />;
  }

  const run = query.data;
  const unfinished = isUnfinished(run);
  const results = readRunResults(run.results);
  return (
    <section aria-label="Selected run" className="flex min-w-0 flex-col gap-4">
      <h2 className="text-base font-semibold break-words">
        {run.name ?? "Unnamed run"} <StatusBadge status={run.status} />
      </h2>
      {unfinished &&
        (run.job_id ? (
          <JobProgress jobId={run.job_id} label="Benchmark" onDone={refresh} />
        ) : (
          <p>This run is waiting to start.</p>
        ))}
      {run.status === "failed" && (
        <p
          role="alert"
          className="rounded-md border border-danger bg-danger-soft p-3 break-words text-danger"
        >
          {run.error ?? "The run failed without a message."}
        </p>
      )}
      {run.status === "completed" &&
        (results ? (
          <SweepResults cells={results.cells} provenance={results.provenance} />
        ) : (
          <p role="alert">This run&apos;s results cannot be shown.</p>
        ))}
    </section>
  );
}

export function MyRuns() {
  const client = useQueryClient();
  const [chosen, setChosen] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const [dialog, setDialog] = useState(false);
  const projects = $api.useQuery(
    "get",
    "/api/v1/projects",
    { params: { query: { per_page: 100 } } },
    ANONYMOUS,
  );
  const list = projects.data?.items ?? [];
  const projectId = chosen || list[0]?.id || "";
  const runs = $api.useQuery(
    "get",
    LIST,
    {
      params: {
        path: { project_id: projectId },
        query: { page, per_page: 20 },
      },
    },
    {
      ...ANONYMOUS,
      enabled: projectId !== "",
      // Only the selected run reports its progress. Nothing is asked while the tab is hidden.
      refetchInterval: (query) =>
        query.state.data?.items.some(isUnfinished) ? REFRESH_MS : false,
    },
  );

  const signedOut =
    (projects.isError && toApiError(projects.error).status === 401) ||
    (runs.isError && toApiError(runs.error).status === 401);
  if (signedOut) {
    return (
      <EmptyState
        title="Sign in to see your runs"
        body="Committed results are public. Running a benchmark on your own documents needs an account."
        action={
          <LinkButton variant="primary" href="/login?next=%2Fbenchmarks">
            Sign in
          </LinkButton>
        }
      />
    );
  }
  if (!projects.data) {
    return projects.isError ? (
      <ErrorState error={projects.error} onRetry={() => projects.refetch()} />
    ) : (
      <LoadingState label="Loading projects" />
    );
  }
  if (list.length === 0) {
    return (
      <EmptyState
        title="No projects yet"
        body="A benchmark runs on a project's documents."
        action={<LinkButton href="/projects">Go to projects</LinkButton>}
      />
    );
  }

  const pages = runs.data
    ? Math.max(1, Math.ceil(runs.data.total / runs.data.per_page))
    : 1;
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <Field
          label="Project"
          hint={projectsCut(projects.data)}
          className="w-full max-w-80"
        >
          <Select
            value={projectId}
            onChange={(event) => {
              setChosen(event.target.value);
              setSelected(null);
              setPage(1);
            }}
          >
            {list.map((project) => (
              <option key={project.id} value={project.id}>
                {project.name}
              </option>
            ))}
          </Select>
        </Field>
        <Button variant="primary" onClick={() => setDialog(true)}>
          Run benchmark
        </Button>
      </div>
      {!runs.data ? (
        runs.isError ? (
          <ErrorState error={runs.error} onRetry={() => runs.refetch()} />
        ) : (
          <LoadingState label="Loading runs" />
        )
      ) : runs.data.items.length === 0 ? (
        <EmptyState
          title="No runs for this project"
          body="Run one to compare configurations on your own documents."
        />
      ) : (
        <>
          <Table aria-label="Benchmark runs">
            <thead>
              <tr>
                <Th>Run</Th>
                <Th>Status</Th>
                <Th numeric>Configurations done</Th>
                <Th>Created (UTC)</Th>
              </tr>
            </thead>
            <tbody>
              {runs.data.items.map((run) => (
                <tr key={run.id} aria-selected={run.id === selected}>
                  <Td className="min-w-40">
                    <button
                      type="button"
                      aria-pressed={run.id === selected}
                      onClick={() => setSelected(run.id)}
                      className="link min-h-6 cursor-pointer text-left break-words"
                    >
                      {run.name ?? "Unnamed run"}
                    </button>
                  </Td>
                  <Td>
                    <StatusBadge status={run.status} />
                  </Td>
                  <Td numeric>
                    {run.completed_queries} of {run.total_queries}
                  </Td>
                  <Td className="font-mono text-xs whitespace-nowrap">
                    {run.created_at.slice(0, 16).replace("T", " ")}
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
          {pages > 1 && (
            <div className="flex items-center gap-2 text-13">
              <Button
                size="sm"
                disabled={page <= 1}
                onClick={() => setPage(page - 1)}
              >
                Previous page
              </Button>
              <span>
                Page {page} of {pages}
              </span>
              <Button
                size="sm"
                disabled={page >= pages}
                onClick={() => setPage(page + 1)}
              >
                Next page
              </Button>
            </div>
          )}
        </>
      )}
      {selected && <RunDetail key={selected} id={selected} />}
      <RunDialog
        open={dialog}
        onOpenChange={setDialog}
        projects={list}
        projectsNote={projectsCut(projects.data)}
        initialProject={projectId}
        onStarted={(run) => {
          setDialog(false);
          setChosen(run.project_id);
          setPage(1);
          setSelected(run.id);
          void client.invalidateQueries({ queryKey: ["get", LIST] });
        }}
      />
    </div>
  );
}
