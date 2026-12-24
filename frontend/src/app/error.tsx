"use client";

import { ErrorState } from "@/components/states";

/** A page that threw while rendering. The navigation stays. */
export default function PageError({
  error,
  retry,
}: {
  error: unknown;
  retry: () => void;
}) {
  return (
    <div className="page pt-8">
      <h1 className="mb-4 text-xl font-semibold">This page failed to load</h1>
      <ErrorState error={error} onRetry={retry} />
    </div>
  );
}
