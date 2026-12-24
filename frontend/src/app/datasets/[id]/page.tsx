import type { Metadata } from "next";
import { Suspense } from "react";

import { DatasetView } from "@/components/datasets/dataset-view";
import { LoadingState } from "@/components/states";

export const metadata: Metadata = { title: "Dataset" };

export default function DatasetPage() {
  return (
    <div className="page">
      <Suspense fallback={<LoadingState label="Loading the dataset" />}>
        <DatasetView />
      </Suspense>
    </div>
  );
}
