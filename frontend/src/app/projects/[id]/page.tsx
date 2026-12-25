import type { Metadata } from "next";
import { Suspense } from "react";

import {
  ProjectSkeleton,
  ProjectView,
} from "@/components/project/project-view";

export const metadata: Metadata = { title: "Project" };

export default function ProjectPage() {
  return (
    <div className="page">
      {/* The view reads the id from the URL, which only the browser knows. */}
      <Suspense fallback={<ProjectSkeleton />}>
        <ProjectView />
      </Suspense>
    </div>
  );
}
