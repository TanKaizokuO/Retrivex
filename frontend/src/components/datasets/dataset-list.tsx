"use client";

import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { ImportDialog } from "@/components/datasets/import-dialog";
import { DatasetSourceBadge } from "@/components/datasets/source-badge";
import { SynthesizeDialog } from "@/components/datasets/synthesize-dialog";
import { JobProgress } from "@/components/job-progress";
import { ProviderBadge } from "@/components/provider-badge";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Field, Select } from "@/components/ui/field";
import { Table, Td, Th } from "@/components/ui/table";
import { $api } from "@/lib/api/client";
import { projectsCut } from "@/lib/projects";
import type { FinishedJob } from "@/lib/sse";

const LIST = "/api/v1/datasets";

/** What a finished synthesis says it did; the job result is untyped in the contract. */
function Outcome({ job }: { job: FinishedJob }) {
  if (job.status !== "completed") return null;
  const result = (job.result ?? {}) as Record<string, unknown>;
  const errors = Array.isArray(result.errors) ? result.errors.map(String) : [];
  return (
    <div className="flex flex-col gap-1">
      <p>
        {String(result.count)} of {String(result.requested)} requested questions
        written, {result.mode === "llm" ? "by the language model" : "offline"}
        {typeof result.rejected === "number" && result.rejected > 0
          ? `; ${result.rejected} rejected`
          : ""}
        .{" "}
        {result.mode === "llm" && typeof result.provider === "string" && (
          <ProviderBadge provider={result.provider} />
        )}
      </p>
      {errors.length > 0 && (
        <ul className="list-disc pl-5 text-xs break-words text-muted">
          {errors.map((error, index) => (
            <li key={index}>{error}</li>
          ))}
        </ul>
      )}
      {typeof result.dataset_id === "string" && (
        <p>
          <Link className="link" href={`/datasets/${result.dataset_id}`}>
            Review the generated dataset
          </Link>
        </p>
      )}
    </div>
  );
}

export function DatasetList() {
  const client = useQueryClient();
  const router = useRouter();
  const [projectId, setProjectId] = useState("");
  const [page, setPage] = useState(1);
  const [dialog, setDialog] = useState<"import" | "synthesize" | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [finished, setFinished] = useState<FinishedJob | null>(null);
  const projects = $api.useQuery("get", "/api/v1/projects", {
    params: { query: { per_page: 100 } },
  });
  const datasets = $api.useQuery("get", LIST, {
    params: {
      query: { page, per_page: 20, project_id: projectId || undefined },
    },
  });
  const list = projects.data?.items ?? [];
  const projectsNote = projectsCut(projects.data);
  const names = new Map(list.map((project) => [project.id, project.name]));
  const refresh = () =>
    void client.invalidateQueries({ queryKey: ["get", LIST] });
  const pages = datasets.data
    ? Math.max(1, Math.ceil(datasets.data.total / datasets.data.per_page))
    : 1;

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <Field
          label="Project"
          hint={projectsNote}
          className="w-full max-w-80"
        >
          <Select
            value={projectId}
            onChange={(event) => {
              setProjectId(event.target.value);
              setPage(1);
            }}
          >
            <option value="">All datasets</option>
            {list.map((project) => (
              <option key={project.id} value={project.id}>
                {project.name}
              </option>
            ))}
          </Select>
        </Field>
        <div className="flex flex-wrap gap-2">
          <Button onClick={() => setDialog("import")}>Import dataset</Button>
          <Button
            variant="primary"
            disabled={list.length === 0}
            onClick={() => setDialog("synthesize")}
          >
            Generate from documents
          </Button>
        </div>
      </div>
      {projects.isError && (
        <ErrorState error={projects.error} onRetry={() => projects.refetch()} />
      )}
      {jobId && (
        <section
          aria-label="Question generation"
          className="flex flex-col gap-2 rounded-md border border-border bg-surface p-3"
        >
          <JobProgress
            key={jobId}
            jobId={jobId}
            label="Generating questions"
            onDone={(job) => {
              setFinished(job);
              refresh();
            }}
          />
          {finished?.jobId === jobId && <Outcome job={finished} />}
        </section>
      )}
      {!datasets.data ? (
        datasets.isError ? (
          <ErrorState
            error={datasets.error}
            onRetry={() => datasets.refetch()}
          />
        ) : (
          <LoadingState label="Loading datasets" />
        )
      ) : datasets.data.items.length === 0 ? (
        <EmptyState
          title={projectId ? "No datasets for this project" : "No datasets yet"}
          body="Import a JSONL file of questions and evidence, or generate one from a project's documents."
        />
      ) : (
        <>
          <Table aria-label="Datasets">
            <thead>
              <tr>
                <Th>Dataset</Th>
                <Th>Source</Th>
                <Th numeric>Items</Th>
                <Th>Project</Th>
                <Th>Updated (UTC)</Th>
              </tr>
            </thead>
            <tbody>
              {datasets.data.items.map((dataset) => (
                <tr key={dataset.id}>
                  <Td className="min-w-40">
                    <Link
                      className="link break-words"
                      href={`/datasets/${dataset.id}`}
                    >
                      {dataset.name}
                    </Link>
                  </Td>
                  <Td>
                    <DatasetSourceBadge source={dataset.source} />
                  </Td>
                  <Td numeric>{dataset.item_count}</Td>
                  <Td className="min-w-32 break-words">
                    {dataset.project_id === null
                      ? "No project"
                      : (names.get(dataset.project_id) ?? "Another project")}
                  </Td>
                  <Td className="font-mono text-xs whitespace-nowrap">
                    {dataset.updated_at.slice(0, 10)}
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
      <ImportDialog
        open={dialog === "import"}
        onOpenChange={(open) => setDialog(open ? "import" : null)}
        projects={list}
        projectsNote={projectsNote}
        initialProject={projectId}
        onAborted={refresh}
        onImported={(dataset) => {
          refresh();
          if ((dataset.unresolved?.length ?? 0) === 0) {
            setDialog(null);
            router.push(`/datasets/${dataset.id}`);
          }
        }}
      />
      <SynthesizeDialog
        open={dialog === "synthesize"}
        onOpenChange={(open) => setDialog(open ? "synthesize" : null)}
        projects={list}
        projectsNote={projectsNote}
        initialProject={projectId || (list[0]?.id ?? "")}
        onStarted={(id) => {
          setDialog(null);
          setFinished(null);
          setJobId(id);
        }}
      />
    </div>
  );
}
