import type { Metadata } from "next";
import { Suspense } from "react";

import { AnalyzeView } from "@/components/analysis/analyze-view";
import { PageHeader } from "@/components/page-header";
import { LoadingState } from "@/components/states";

export const metadata: Metadata = { title: "Analyze" };

export default function AnalyzePage() {
  return (
    <div className="page">
      <PageHeader
        title="Analyse documents"
        description="Get a chunking and retrieval recommendation for one file, several files, a folder or a ZIP. Analysing stores nothing."
      />
      <Suspense fallback={<LoadingState label="Loading the page" />}>
        <AnalyzeView />
      </Suspense>
    </div>
  );
}
