"use client";

import { useState } from "react";

import { Builder } from "@/components/builder/builder";
import { ErrorState, LoadingState, NotFoundState } from "@/components/states";
import { $api } from "@/lib/api/client";
import { toApiError } from "@/lib/api/errors";

/**
 * The last data there was. A builder hidden for minutes may find its query dropped from the cache;
 * it must not be taken down, with its unsaved edits, while the query is asked again.
 */
function useKept<T>(data: T | undefined): T | undefined {
  const [kept, setKept] = useState(data);
  if (data !== undefined && data !== kept) setKept(data);
  return data ?? kept;
}

export function BuilderScreen({ id }: { id: string }) {
  const stored = $api.useQuery("get", "/api/v1/pipelines/{pipeline_id}", {
    params: { path: { pipeline_id: id } },
  });
  const rules = $api.useQuery("get", "/api/v1/pipelines/rules");
  const vocabulary = $api.useQuery("get", "/api/v1/vocabulary");
  const pipeline = useKept(stored.data);
  const table = useKept(rules.data);
  const words = useKept(vocabulary.data);

  // 422: the address does not hold an id at all.
  const status = stored.isError ? toApiError(stored.error).status : 0;
  if (status === 404 || status === 422) {
    return (
      <div className="page">
        <NotFoundState
          what="pipeline"
          href="/pipelines"
          linkLabel="Back to pipelines"
        />
      </div>
    );
  }
  if (!pipeline || !table || !words) {
    const failed = [stored, rules, vocabulary].find((q) => q.isError);
    return (
      <div className="page">
        {failed ? (
          <ErrorState
            error={failed.error}
            onRetry={() => {
              for (const query of [stored, rules, vocabulary]) {
                if (query.isError) void query.refetch();
              }
            }}
          />
        ) : (
          <LoadingState label="Loading the pipeline" />
        )}
      </div>
    );
  }
  return <Builder pipeline={pipeline} rules={table} vocabulary={words} />;
}
