import { MutationCache, QueryCache, QueryClient } from "@tanstack/react-query";

import { toast } from "@/components/ui/toast";
import { ApiError, isAbortError, toApiError } from "@/lib/api/errors";
import { redirectIfSignedOut, type Navigate } from "@/lib/session";

declare module "@tanstack/react-query" {
  interface Register {
    queryMeta: {
      /** A 401 is an expected answer: do not leave for the login page. */
      anonymous?: boolean;
    };
    mutationMeta: {
      anonymous?: boolean;
      /** The caller shows the error itself: no toast. */
      silent?: boolean;
    };
  }
}

const RETRIED_STATUSES = new Set([502, 503, 504]);

/**
 * Two more tries, and only when the server may simply not have been reachable. A query may be a
 * POST, which may be a paid model call that is still running: only a GET or HEAD is sent again.
 */
export function shouldRetry(failureCount: number, error: unknown): boolean {
  return (
    failureCount < 2 &&
    error instanceof ApiError &&
    (error.method === "GET" || error.method === "HEAD") &&
    (error.code === "NETWORK" || RETRIED_STATUSES.has(error.status))
  );
}

export function makeQueryClient(
  options: { navigate?: Navigate } = {},
): QueryClient {
  return new QueryClient({
    // Query errors are shown where the data would be, never as a toast.
    queryCache: new QueryCache({
      onError: (error, query) => {
        if (!query.meta?.anonymous) {
          redirectIfSignedOut(error, options.navigate);
        }
      },
    }),
    mutationCache: new MutationCache({
      onError: (error, _variables, _context, mutation) => {
        if (isAbortError(error)) return;
        const left =
          !mutation.meta?.anonymous &&
          redirectIfSignedOut(error, options.navigate);
        if (!left && !mutation.meta?.silent) toast.error(toApiError(error));
      },
    }),
    defaultOptions: {
      queries: { retry: shouldRetry },
      mutations: { retry: false },
    },
  });
}

let browserClient: QueryClient | undefined;

/** One client for the browser; a new one for each server render, so requests share nothing. */
export function getQueryClient(): QueryClient {
  if (typeof window === "undefined") return makeQueryClient();
  return (browserClient ??= makeQueryClient());
}
