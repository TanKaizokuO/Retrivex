import type { Metadata } from "next";
import { Suspense } from "react";

import { DashboardView } from "@/components/dashboard/dashboard-view";
import { PageHeader } from "@/components/page-header";
import { LoadingState } from "@/components/states";

export const metadata: Metadata = { title: "Dashboard" };

export default function DashboardPage() {
  return (
    <div className="page">
      <PageHeader
        title="Dashboard"
        description="Totals and recent projects cover active projects only."
      />
      <Suspense fallback={<LoadingState label="Loading the dashboard" />}>
        <DashboardView />
      </Suspense>
    </div>
  );
}
