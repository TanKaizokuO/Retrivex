import type { Metadata } from "next";
import { Suspense } from "react";

import { BuilderScreen } from "@/components/builder/builder-screen";
import { LoadingState } from "@/components/states";

export const metadata: Metadata = { title: "Pipeline" };

// The id is read from this segment's own params, not from the address bar: a hidden page of
// another pipeline must keep showing its own.
async function Screen({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <BuilderScreen key={id} id={id} />;
}

export default function PipelinePage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  return (
    <Suspense
      fallback={
        <div className="page">
          <LoadingState label="Loading the pipeline" />
        </div>
      }
    >
      <Screen params={params} />
    </Suspense>
  );
}
