/** How a refused request is told: what every place that shows one says about trying again. */
import type { ApiError } from "@/lib/api/errors";

/**
 * Limits of the account or of what was sent, and a file without text: the same request is refused
 * again. The others (busy, too many uploads at once, a body that took too long, a server error)
 * may pass next time.
 */
const LASTING = new Set([
  "analysis_limit",
  "extraction_limit",
  "no_text",
  "too_much_text",
  "quota_exceeded",
  "dataset_limit",
  "request_too_large",
]);

export function retryHelps(error: ApiError): boolean {
  return !LASTING.has(String(error.details.reason));
}

/** The wait the server asked for, when it asked for one. */
export function waitNote(error: ApiError): string | null {
  return error.retryAfter === null
    ? null
    : `Try again in ${error.retryAfter} seconds.`;
}
