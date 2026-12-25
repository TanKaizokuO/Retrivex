import type { Metadata } from "next";
import { Suspense } from "react";

import { PageHeader } from "@/components/page-header";
import { LoadingState } from "@/components/states";
import { Visualizer } from "@/components/visualizer/visualizer";

export const metadata: Metadata = { title: "Visualizer" };

export default function VisualizerPage() {
  return (
    <div className="page">
      <PageHeader
        title="Chunk visualizer"
        description="See where a chunking method cuts a document. A preview stores nothing."
      />
      {/* The view reads the URL, which only the browser knows. */}
      <Suspense fallback={<LoadingState label="Loading the visualizer" />}>
        <Visualizer />
      </Suspense>
    </div>
  );
}
