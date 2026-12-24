import createClient, { type Middleware } from "openapi-fetch";
import createQueryClient from "openapi-react-query";

import {
  errorFromResponse,
  isAbortError,
  networkError,
} from "@/lib/api/errors";
import type { paths } from "@/lib/api/schema";

export { ApiError, isAbortError, toApiError } from "@/lib/api/errors";

/** Every non-2xx answer and every failed request is thrown as an `ApiError`. */
const errors: Middleware = {
  async onResponse({ response }) {
    if (response.ok) return;
    const body = await response.text().catch((error: unknown) => {
      if (isAbortError(error)) throw error;
      return "";
    });
    throw errorFromResponse(response.status, body, (name) =>
      response.headers.get(name),
    );
  },
  onError({ error, request }) {
    // An abort is the caller's own doing and passes through unchanged.
    if (request.signal.aborted || isAbortError(error)) return;
    return networkError();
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
