/**
 * The only way from the browser to the API: `/api/v1/*` on the web origin is passed to the origin
 * in `RETRIVEX_API_URL`. Everything is an allowlist: the path, both header sets and the one cookie.
 * Bodies stream both ways; the API enforces their sizes. Bodies, cookies and query strings are
 * never logged, and no answer built here names the upstream or repeats an internal error.
 */
import { isIP } from "node:net";

export type ProxyEnv = Readonly<Record<string, string | undefined>>;

const SESSION_COOKIE = "retrivex_session";
const DEFAULT_API_URL = "http://127.0.0.1:8000";
/** Also the longest wait `fetch` itself allows for response headers. */
const DEFAULT_TIMEOUT_SECONDS = 300;
const SESSION_PROBE_MS = 5000;

const REQUEST_HEADERS = [
  "accept",
  "content-type",
  "range",
  "if-none-match",
  "last-event-id",
] as const;

const RESPONSE_HEADERS = [
  "content-type",
  "content-length",
  "content-disposition",
  "content-range",
  "accept-ranges",
  "etag",
  "last-modified",
  "cache-control",
  "retry-after",
  "x-request-id",
  "x-content-type-options",
] as const;

/** Errors raised before a connection exists, so nothing of an upload was sent. */
const CONNECT_ERRORS = new Set([
  "ECONNREFUSED",
  "ENOTFOUND",
  "EAI_AGAIN",
  "EHOSTUNREACH",
  "ENETUNREACH",
]);
const TIMEOUT_ERRORS = new Set([
  "ETIMEDOUT",
  "UND_ERR_CONNECT_TIMEOUT",
  "UND_ERR_HEADERS_TIMEOUT",
]);

export const UPLOAD_INTERRUPTED =
  "The upload was interrupted. The file may be over the size limit.";

function refuse(status: number, code: string, message: string): Response {
  const requestId = crypto.randomUUID();
  return Response.json(
    { error: { code, message, request_id: requestId, details: {} } },
    {
      status,
      headers: {
        "cache-control": "no-store",
        "x-content-type-options": "nosniff",
        "x-request-id": requestId,
      },
    },
  );
}

function upstreamError(status: number, message: string): Response {
  return refuse(status, "EXTERNAL_SERVICE_ERROR", message);
}

/** `scheme://host[:port]` of the API, or null when the setting is anything more or other. */
function apiOrigin(env: ProxyEnv): string | null {
  const value = env.RETRIVEX_API_URL || DEFAULT_API_URL;
  try {
    const url = new URL(value);
    const plain =
      (url.protocol === "http:" || url.protocol === "https:") &&
      !url.username &&
      !url.password &&
      url.pathname === "/" &&
      !url.search &&
      !url.hash &&
      !value.includes("?") &&
      !value.includes("#");
    return plain ? url.origin : null;
  } catch {
    return null;
  }
}

/**
 * The URL parser has already resolved `..` and `%2e%2e`. The API decodes the path once more, so
 * `%2F..%2F` must not survive either. An encoded slash on its own stays: model ids have one.
 */
function isApiPath(pathname: string): boolean {
  const root = "/api/v1/";
  if (!pathname.startsWith(root) || pathname === root) return false;
  let decoded: string;
  try {
    decoded = decodeURIComponent(pathname);
  } catch {
    return false;
  }
  if (/[\u0000-\u001f\u007f]/.test(decoded)) return false;
  return !decoded.split(/[/\\]/).some((part) => part === "." || part === "..");
}

/** SameSite=Lax lets a sibling subdomain or another local port send the cookie, so check here. */
function isSameOrigin(headers: Headers): boolean {
  const site = headers.get("sec-fetch-site");
  if (site !== null) return site === "same-origin";
  const origin = headers.get("origin");
  const host = headers.get("host");
  if (!origin || !host) return false;
  try {
    const from = new URL(origin);
    if (from.protocol !== "http:" && from.protocol !== "https:") return false;
    // Parsing Host with the same scheme drops a default port from both.
    return from.host === new URL(`${from.protocol}//${host}`).host;
  } catch {
    return false;
  }
}

function sessionCookie(header: string | null): string | null {
  for (const part of header?.split(";") ?? []) {
    const equals = part.indexOf("=");
    if (equals > 0 && part.slice(0, equals).trim() === SESSION_COOKIE) {
      return `${SESSION_COOKIE}=${part.slice(equals + 1).trim()}`;
    }
  }
  return null;
}

function upstreamHeaders(request: Request, env: ProxyEnv): Headers {
  const headers = new Headers();
  // `fetch` adds this itself to a range request.
  if (!request.headers.has("range")) {
    headers.set("accept-encoding", "identity");
  }
  for (const name of REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  const length = request.headers.get("content-length");
  if (request.body && length !== null && /^\d+$/.test(length)) {
    headers.set("content-length", length);
  }
  const cookie = sessionCookie(request.headers.get("cookie"));
  if (cookie) headers.set("cookie", cookie);
  // A visitor can forge X-Forwarded-For, so it is read only when a reverse proxy in front of
  // this server appends to it, and then only the entry that proxy added.
  if (env.RETRIVEX_WEB_TRUSTED_PROXY === "true") {
    const last = request.headers
      .get("x-forwarded-for")
      ?.split(",")
      .at(-1)
      ?.trim();
    if (last && isIP(last)) headers.set("x-forwarded-for", last);
  }
  return headers;
}

function errorCode(error: unknown): string | undefined {
  const cause = (error as { cause?: unknown } | null)?.cause as
    | { code?: string; errors?: { code?: string }[] }
    | undefined;
  return cause?.code ?? cause?.errors?.[0]?.code;
}

function relay(method: string, upstream: Response): Response {
  const headers = new Headers();
  for (const name of RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  for (const cookie of upstream.headers.getSetCookie()) {
    headers.append("set-cookie", cookie);
  }
  headers.set("x-content-type-options", "nosniff");
  if (!headers.has("cache-control")) {
    headers.set("cache-control", "private, no-cache");
  }
  // `fetch` decodes a compressed answer, so its length would cut the body short.
  const encoding = upstream.headers.get("content-encoding");
  if (encoding && encoding !== "identity") headers.delete("content-length");
  if (headers.get("content-type")?.startsWith("text/event-stream")) {
    // Without `no-transform` Next's gzip holds events back.
    headers.set("cache-control", "no-cache, no-transform");
    headers.set("x-accel-buffering", "no");
    headers.delete("content-length");
  }
  const empty = method === "HEAD" || [204, 205, 304].includes(upstream.status);
  if (empty) void upstream.body?.cancel();
  return new Response(empty ? null : upstream.body, {
    status: upstream.status,
    headers,
  });
}

/**
 * The API refuses an upload without a session before reading it and closes the connection, so
 * its 401 is usually lost on the way. Ask again without the file; null when the session is good
 * or the question cannot be answered.
 */
async function sessionRefusal(
  origin: string,
  request: Request,
  env: ProxyEnv,
): Promise<Response | null> {
  const headers = upstreamHeaders(request, env);
  headers.delete("content-type");
  headers.delete("content-length");
  try {
    const answer = await fetch(`${origin}/api/v1/auth/me`, {
      headers,
      signal: AbortSignal.any([
        request.signal,
        AbortSignal.timeout(SESSION_PROBE_MS),
      ]),
      redirect: "manual",
      cache: "no-store",
    });
    if (answer.status === 401) return relay("GET", answer);
    void answer.body?.cancel();
  } catch {
    // The API is gone altogether: report the upload.
  }
  return null;
}

export async function proxyRequest(
  request: Request,
  env: ProxyEnv = process.env,
): Promise<Response> {
  const url = new URL(request.url);
  const method = request.method;
  const log = (reason: string) =>
    console.error(`api proxy: ${method} ${url.pathname}: ${reason}`);

  const origin = apiOrigin(env);
  if (!origin) {
    log("RETRIVEX_API_URL is not a plain http(s) origin");
    return upstreamError(502, "The API is not configured.");
  }
  const notFound = () => refuse(404, "NOT_FOUND", "Not found");
  if (!isApiPath(url.pathname)) return notFound();
  const target = new URL(origin + url.pathname + url.search);
  if (target.origin !== origin || !isApiPath(target.pathname)) return notFound();

  if (method !== "GET" && method !== "HEAD" && !isSameOrigin(request.headers)) {
    return refuse(
      403,
      "PERMISSION_DENIED",
      "Cross-site requests are not allowed.",
    );
  }

  // The wait for response headers starts once the whole body has been passed on, so a slow
  // upload is not cut. It never covers the response body: event streams stay open.
  const timeout = new AbortController();
  const seconds = Number(env.RETRIVEX_WEB_API_TIMEOUT_SECONDS);
  let timer: ReturnType<typeof setTimeout> | undefined;
  let answered = false;
  const startTimer = () => {
    if (answered) return;
    timer = setTimeout(
      () => timeout.abort(),
      (seconds > 0 ? seconds : DEFAULT_TIMEOUT_SECONDS) * 1000,
    );
  };
  let body: ReadableStream<Uint8Array> | undefined;
  if (request.body) {
    body = request.body.pipeThrough(
      new TransformStream<Uint8Array, Uint8Array>({ flush: startTimer }),
    );
  } else {
    startTimer();
  }

  try {
    const upstream = await fetch(target, {
      method,
      headers: upstreamHeaders(request, env),
      body,
      duplex: "half",
      signal: AbortSignal.any([request.signal, timeout.signal]),
      redirect: "manual",
      cache: "no-store",
    } as RequestInit);

    const status = upstream.status;
    if (status >= 300 && status < 400 && status !== 304) {
      // Its Location would name the upstream host.
      void upstream.body?.cancel();
      log(`upstream answered ${status}`);
      return upstreamError(502, "The API sent an unexpected redirect.");
    }
    const type = upstream.headers.get("content-type") ?? "";
    if (status >= 500 && !type.startsWith("application/json")) {
      // Not our envelope: a gateway page or a traceback, which may name internal hosts.
      void upstream.body?.cancel();
      log(`upstream answered ${status}`);
      return upstreamError(status, "The API failed to answer.");
    }
    return relay(method, upstream);
  } catch (error) {
    // The client is gone; nobody reads this.
    if (request.signal.aborted) return new Response(null, { status: 499 });
    const code = errorCode(error);
    log(code ?? (timeout.signal.aborted ? "timeout" : "request failed"));
    if (timeout.signal.aborted || (code && TIMEOUT_ERRORS.has(code))) {
      return upstreamError(504, "The API did not answer in time.");
    }
    const uploading = request.headers
      .get("content-type")
      ?.startsWith("multipart/");
    if (uploading && !(code && CONNECT_ERRORS.has(code))) {
      return (
        (await sessionRefusal(origin, request, env)) ??
        upstreamError(502, UPLOAD_INTERRUPTED)
      );
    }
    return upstreamError(502, "The API could not be reached.");
  } finally {
    answered = true;
    clearTimeout(timer);
  }
}
