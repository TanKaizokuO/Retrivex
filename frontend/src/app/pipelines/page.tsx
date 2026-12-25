import type { Metadata } from "next";
import { Suspense } from "react";

import { PipelinesView } from "@/components/pipelines/pipelines-view";
import { LoadingState } from "@/components/states";

export const metadata: Metadata = { title: "Pipelines" };

export default function PipelinesPage() {
  return (
    <div className="page">
      <Suspense fallback={<LoadingState label="Loading pipelines" />}>
        <PipelinesView />
      </Suspense>
    </div>
  );
}
