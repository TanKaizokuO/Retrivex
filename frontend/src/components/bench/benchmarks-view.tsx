"use client";

import { useState } from "react";

import { CommittedResults } from "@/components/bench/committed-results";
import { MyRuns } from "@/components/bench/my-runs";
import { Tabs } from "@/components/ui/tabs";

export function BenchmarksView() {
  const [tab, setTab] = useState("committed");
  return (
    <Tabs
      value={tab}
      onValueChange={setTab}
      items={[
        { value: "committed", label: "Committed results" },
        { value: "runs", label: "My runs" },
      ]}
    >
      {tab === "committed" ? <CommittedResults /> : <MyRuns />}
    </Tabs>
  );
}
