"use client";

import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";

/** "5 s", "1 min 5 s". */
export function elapsedText(ms: number): string {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  const minutes = Math.floor(seconds / 60);
  return minutes ? `${minutes} min ${seconds % 60} s` : `${seconds} s`;
}

/** Counts while the page is shown; the start was noted when the request was made. */
function Elapsed({ startedAt }: { startedAt: number }) {
  const [now, setNow] = useState(startedAt);
  useEffect(() => {
    const tick = () => setNow(Date.now());
    const first = setTimeout(tick, 0);
    const timer = setInterval(tick, 1000);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, []);
  return (
    <p className="text-13 text-muted">
      Time elapsed:{" "}
      <span className="font-mono">{elapsedText(now - startedAt)}</span>
    </p>
  );
}

/** The one request of an analysis: its upload, then the server's work, and Cancel. */
export function AnalysisProgress({
  what,
  percent,
  startedAt,
  onCancel,
}: {
  /** "report.pdf" or "3 files". */
  what: string;
  percent: number;
  startedAt: number;
  onCancel: () => void;
}) {
  const uploading = percent < 100;
  return (
    <div className="flex min-w-0 flex-col items-start gap-2">
      {uploading ? (
        <Progress
          className="w-full wrap-anywhere"
          value={percent}
          label={`Uploading ${what}`}
        />
      ) : null}
      <p role="status" className="wrap-anywhere">
        {uploading ? "" : `Analysing ${what}. This can take up to 5 minutes.`}
      </p>
      <Elapsed key={startedAt} startedAt={startedAt} />
      <Button size="sm" onClick={onCancel}>
        Cancel analysis
      </Button>
    </div>
  );
}
