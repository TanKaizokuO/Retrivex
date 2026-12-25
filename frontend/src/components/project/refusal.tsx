import type { ApiError } from "@/lib/api/errors";
import { waitNote } from "@/lib/refusal";

/** A request the server refused, where it was made: its message, and how long to wait. */
export function Refusal({ error }: { error: ApiError }) {
  return (
    <div role="alert" className="rounded-md bg-danger-soft p-3 text-danger">
      <p className="wrap-anywhere">{error.message}</p>
      {waitNote(error) ? <p>{waitNote(error)}</p> : null}
      {error.requestId ? (
        <p className="font-mono text-xs break-all">
          Request ID: {error.requestId}
        </p>
      ) : null}
    </div>
  );
}
