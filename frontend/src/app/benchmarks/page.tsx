import type { Metadata } from "next";
import { Suspense } from "react";

import { BenchmarksView } from "@/components/bench/benchmarks-view";
import { PageHeader } from "@/components/page-header";
import { LoadingState } from "@/components/states";
import { LinkButton } from "@/components/ui/button";

export const metadata: Metadata = { title: "Benchmarks" };

export default function BenchmarksPage() {
  return (
    <div className="page">
      <PageHeader
        title="Benchmarks"
        description="Committed results as they were measured, and sweeps on your own documents. Every table names its embedder and who wrote its questions."
        actions={<LinkButton href="/datasets">Datasets</LinkButton>}
      />
      <Suspense fallback={<LoadingState label="Loading benchmarks" />}>
        <BenchmarksView />
      </Suspense>
    </div>
  );
}
