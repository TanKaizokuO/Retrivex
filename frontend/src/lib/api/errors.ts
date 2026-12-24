/** The API's error envelope, `{error: {code, message, request_id, details}}`, as one class. */
export class ApiError extends Error {
  /** HTTP status; 0 when no answer arrived. */
  readonly status: number;
  /** The envelope's code, `NETWORK` for no answer, `UNKNOWN` for a body that is not ours. */
  readonly code: string;
  readonly requestId: string | null;
  readonly details: Record<string, unknown>;
  /** Seconds to wait, from `Retry-After`. */
  readonly retryAfter: number | null;
  /** The request's method, when known. Only a GET or HEAD is sent again. */
  readonly method: string | null;

  constructor(init: {
    status: number;
    code: string;
    message: string;
    requestId?: string | null;
    details?: Record<string, unknown>;
    retryAfter?: number | null;
    method?: string | null;
  }) {
    super(init.message);
    this.name = "ApiError";
    this.status = init.status;
    this.code = init.code;
    this.requestId = init.requestId ?? null;
    this.details = init.details ?? {};
    this.retryAfter = init.retryAfter ?? null;
    this.method = init.method ?? null;
  }
}

export function networkError(method?: string): ApiError {
  return new ApiError({
    method,
    status: 0,
    code: "NETWORK",
    message:
      "Could not reach the server. Check your connection and try again.",
  });
}

export function isAbortError(error: unknown): boolean {
  return (error as { name?: unknown } | null)?.name === "AbortError";
}

/** An `ApiError` from a non-2xx answer: its status, its body text and its headers. */
export function errorFromResponse(
  status: number,
  body: string,
  header: (name: string) => string | null,
  method?: string,
): ApiError {
  const wait = Number(header("retry-after") ?? Number.NaN);
  const common = {
    method,
    status,
    requestId: header("x-request-id"),
    retryAfter: Number.isFinite(wait) && wait >= 0 ? wait : null,
  };
  try {
    const { error } = JSON.parse(body) as {
      error?: {
        code?: unknown;
        message?: unknown;
        request_id?: unknown;
        details?: Record<string, unknown>;
      };
    };
    if (typeof error?.code === "string" && typeof error.message === "string") {
      return new ApiError({
        ...common,
        code: error.code,
        message: error.message,
        requestId:
          typeof error.request_id === "string"
            ? error.request_id
            : common.requestId,
        details: error.details ?? {},
      });
    }
  } catch {
    // Not JSON: a gateway page, say. Its text is not shown.
  }
  return new ApiError({
    ...common,
    code: "UNKNOWN",
    message: `The request failed (HTTP ${status}).`,
  });
}

/**
 * For places that take `unknown`. The generated types name FastAPI's default 422 body as the
 * error type; what is really thrown is an `ApiError`, so narrow with this.
 */
export function toApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error;
  return new ApiError({
    status: 0,
    code: "UNKNOWN",
    message: "Something went wrong. Try again.",
  });
}
