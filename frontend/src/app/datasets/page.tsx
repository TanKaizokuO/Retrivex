import type { Metadata } from "next";
import { Suspense } from "react";

import { DatasetList } from "@/components/datasets/dataset-list";
import { PageHeader } from "@/components/page-header";
import { LoadingState } from "@/components/states";
import { LinkButton } from "@/components/ui/button";

export const metadata: Metadata = { title: "Datasets" };

export default function DatasetsPage() {
  return (
    <div className="page">
      <PageHeader
        title="Datasets"
        description="Questions with expected answers and evidence quotes, to benchmark configurations against."
        actions={<LinkButton href="/benchmarks">Benchmarks</LinkButton>}
      />
      <Suspense fallback={<LoadingState label="Loading datasets" />}>
        <DatasetList />
      </Suspense>
    </div>
  );
}
