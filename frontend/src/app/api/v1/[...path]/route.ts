import { proxyRequest } from "@/server/api-proxy";

// Every method goes to the API unchanged; the rules are in `server/api-proxy.ts`.
// The matcher in `proxy.ts` must never cover these paths: Next would buffer the body and cut it.
function handle(request: Request): Promise<Response> {
  return proxyRequest(request);
}

export {
  handle as DELETE,
  handle as GET,
  handle as HEAD,
  handle as PATCH,
  handle as POST,
  handle as PUT,
};
