import type { Metadata } from "next";
import { Suspense } from "react";

import { PageHeader } from "@/components/page-header";
import { ProjectsView } from "@/components/projects/projects-view";
import { LoadingState } from "@/components/states";

export const metadata: Metadata = { title: "Projects" };

export default function ProjectsPage() {
  return (
    <div className="page">
      {/* The view reads the tab from the URL, which only the browser knows. */}
      <Suspense
        fallback={
          <>
            <PageHeader title="Projects" />
            <LoadingState label="Loading projects" />
          </>
        }
      >
        <ProjectsView />
      </Suspense>
    </div>
  );
}
