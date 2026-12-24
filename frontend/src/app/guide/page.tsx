import type { Metadata } from "next";
import { Suspense } from "react";

import { GuideView } from "@/components/guide/guide-view";
import { PageHeader } from "@/components/page-header";
import { LoadingState } from "@/components/states";
import { LinkButton } from "@/components/ui/button";

export const metadata: Metadata = { title: "Guide" };

export default function GuidePage() {
  return (
    <div className="page">
      <PageHeader
        title="Strategy guide"
        description="What each chunking, retrieval and reranking strategy does, when to use it and what it needs. The ratings are the guide's advice, not measurements of your documents."
        actions={<LinkButton href="/benchmarks">Benchmarks</LinkButton>}
      />
      <Suspense fallback={<LoadingState label="Loading the guide" />}>
        <GuideView />
      </Suspense>
    </div>
  );
}
