import createClient, { type Middleware, type ParseAs } from "openapi-fetch";
import createQueryClient from "openapi-react-query";

import {
  ApiError,
  errorFromResponse,
  isAbortError,
  networkError,
} from "@/lib/api/errors";
import type { paths } from "@/lib/api/schema";

export { ApiError, isAbortError, toApiError } from "@/lib/api/errors";

/**
 * openapi-fetch reads a successful body after the middleware, where a cut or unreadable one would
 * escape as a `TypeError` or `SyntaxError`. So JSON answers are read here. Downloads (another
 * `parseAs`) and event streams are left as streams.
 */
async function readJson(
  request: Request,
  response: Response,
  parseAs: ParseAs,
): Promise<Response | undefined> {
  const { status, statusText, headers } = response;
  const type = headers.get("content-type") ?? "";
  if (parseAs !== "json" || type.startsWith("text/event-stream")) return;
  if (!response.body) return;

  let text: string;
  try {
    text = await response.text();
  } catch (error) {
    if (request.signal.aborted || isAbortError(error)) throw error;
    throw networkError(request.method);
  }
  try {
    if (text) JSON.parse(text);
  } catch {
    throw new ApiError({
      status,
      code: "UNKNOWN",
      message: "The server's answer could not be read. Try again.",
      requestId: headers.get("x-request-id"),
      method: request.method,
    });
  }
  return new Response(text || null, { status, statusText, headers });
}

/** Every non-2xx answer and every failed request is thrown as an `ApiError`. */
const errors: Middleware = {
  async onResponse({ request, response, options }) {
    if (response.ok) return readJson(request, response, options.parseAs);
    const body = await response.text().catch((error: unknown) => {
      if (isAbortError(error)) throw error;
      return "";
    });
    throw errorFromResponse(
      response.status,
      body,
      (name) => response.headers.get(name),
      request.method,
    );
  },
  onError({ error, request }) {
    // An abort is the caller's own doing and passes through unchanged.
    if (request.signal.aborted || isAbortError(error)) return;
    return networkError(request.method);
  },
};

export const api = createClient<paths>({
  // The paths in the contract start with `/api/v1`. Nothing is requested while prerendering.
  baseUrl: typeof window === "undefined" ? "" : window.location.origin,
  fetch: (request) => globalThis.fetch(request),
});
api.use(errors);

/** TanStack Query hooks over `api`; a query's key is `[method, path, init]`. */
export const $api = createQueryClient(api);
