import { Button } from "@/components/ui/button";

/** Shown while the running jobs of a project cannot be asked for; nothing is started then. */
export function LookupFailed({ onRetry }: { onRetry: () => void }) {
  return (
    <div role="alert" className="flex flex-wrap items-center gap-2">
      <p className="text-danger">
        Could not check whether a run is already going.
      </p>
      <Button size="sm" onClick={onRetry}>
        Retry
      </Button>
    </div>
  );
}
