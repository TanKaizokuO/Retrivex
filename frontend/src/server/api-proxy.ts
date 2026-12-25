/**
 * The only way from the browser to the API: `/api/v1/*` on the web origin is passed to the origin
 * in `RETRIVEX_API_URL`. Everything is an allowlist: the path, both header sets and the one cookie.
 * Bodies stream both ways; the API enforces their sizes. Bodies, cookies and query strings are
 * never logged, and no answer built here names the upstream or repeats an internal error.
 */
import http, { type IncomingMessage } from "node:http";
import https from "node:https";
import { isIP } from "node:net";
import { pipeline, Readable, Transform } from "node:stream";
import { buffer } from "node:stream/consumers";
import type { ReadableStream as NodeReadableStream } from "node:stream/web";
import { createBrotliDecompress, createUnzip } from "node:zlib";

export type ProxyEnv = Readonly<Record<string, string | undefined>>;

/** The API reads the `__Host-` name when its cookie is `Secure`, and the plain one otherwise. */
const SESSION_COOKIES = [
  "__Host-retrivex_session",
  "retrivex_session",
] as const;
const DEFAULT_API_URL = "http://127.0.0.1:8000";
/** Also the longest wait `fetch` itself allows for response headers. */
const DEFAULT_TIMEOUT_SECONDS = 300;
const SESSION_PROBE_MS = 5000;
/** As long as `fetch` waits for a connection. */
const CONNECT_TIMEOUT_MS = 10_000;
/** Statuses whose answer has no body. */
const NULL_BODY = [101, 103, 204, 205, 304];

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
  "The upload was interrupted. It may have taken too long, or the file may be over the size limit.";
export const REQUEST_INTERRUPTED =
  "The request was interrupted. It may be over the size limit.";
const UNREACHABLE = "The API could not be reached.";
/** The client's body does not match its Content-Length: the API did not break it off. */
const WRONG_LENGTH = "ERR_BODY_LENGTH_MISMATCH";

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

/**
 * A sibling subdomain can plant a second cookie under the plain name (never under `__Host-`), and
 * give it a longer path so that the browser sends it first. Nothing tells which one is ours, so
 * two that differ mean that name is not passed on.
 */
function sessionCookie(header: string | null): string | null {
  const parts = header?.split(";") ?? [];
  const kept = SESSION_COOKIES.flatMap((name) => {
    const values = new Set<string>();
    for (const part of parts) {
      const equals = part.indexOf("=");
      if (equals > 0 && part.slice(0, equals).trim() === name) {
        values.add(part.slice(equals + 1).trim());
      }
    }
    const [value] = values;
    return values.size === 1 ? [`${name}=${value}`] : [];
  });
  return kept.length > 0 ? kept.join("; ") : null;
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

/** `fetch` puts the reason in `cause`; `http.request` raises it as it is. */
function errorCode(error: unknown): string | undefined {
  type Coded = { code?: string; errors?: { code?: string }[] };
  const outer = error as (Coded & { cause?: Coded }) | null;
  const reason = outer?.cause ?? outer;
  return reason?.code ?? reason?.errors?.[0]?.code;
}

/** The API never compresses (`accept-encoding: identity`); decoded all the same, as `fetch` does. */
function decoded(incoming: IncomingMessage): Readable {
  const encoding = incoming.headers["content-encoding"];
  const decoder =
    encoding === "br"
      ? createBrotliDecompress()
      : encoding === "gzip" || encoding === "deflate"
        ? createUnzip()
        : null;
  return decoder ? pipeline(incoming, decoder, () => {}) : incoming;
}

async function received(incoming: IncomingMessage): Promise<Response> {
  const headers = new Headers();
  for (let at = 0; at < incoming.rawHeaders.length; at += 2) {
    headers.append(incoming.rawHeaders[at]!, incoming.rawHeaders[at + 1]!);
  }
  const status = incoming.statusCode!;
  let body: BodyInit | null = null;
  if (NULL_BODY.includes(status)) {
    incoming.resume();
  } else if (status >= 400) {
    // A refusal can come while the body is still being sent, and the connection then breaks:
    // take the whole answer at once.
    body = new Uint8Array(await buffer(decoded(incoming)));
  } else {
    body = Readable.toWeb(decoded(incoming)) as ReadableStream<Uint8Array>;
  }
  return new Response(body, { status, headers });
}

/**
 * A request with a body. `fetch` takes the body as fast as the client sends it and holds what
 * the API has not read yet, so large uploads filled this server's memory; `pipeline` reads only
 * as fast as the API does. `passed` is called once the whole body has been passed on.
 */
function sendBody(
  target: URL,
  method: string,
  headers: Headers,
  body: ReadableStream<Uint8Array>,
  signal: AbortSignal,
  passed: () => void,
): Promise<Response> {
  const declared = headers.get("content-length");
  const sent: Record<string, string> = Object.fromEntries(headers);
  // Exactly one framing header. With neither, Node sends a DELETE's body unframed, which the
  // API would read as the next request.
  if (declared === null) sent["transfer-encoding"] = "chunked";

  let length = 0;
  const wrongLength = () =>
    Object.assign(new Error("wrong body length"), { code: WRONG_LENGTH });
  const counted = new Transform({
    transform(chunk: Uint8Array, _, done) {
      length += chunk.length;
      if (declared !== null && length > Number(declared)) done(wrongLength());
      else done(null, chunk);
    },
    flush(done) {
      if (declared !== null && length !== Number(declared)) done(wrongLength());
      else {
        passed();
        done();
      }
    },
  });

  return new Promise((resolve, reject) => {
    let answered = false;
    // A new connection each time: a kept one that the API has just closed would fail an upload.
    const outgoing = (target.protocol === "https:" ? https : http).request(
      target,
      { method, headers: sent, signal, agent: false },
    );
    const connecting = setTimeout(
      () =>
        outgoing.destroy(
          Object.assign(new Error("connect timeout"), { code: "ETIMEDOUT" }),
        ),
      CONNECT_TIMEOUT_MS,
    );
    const failed = (error: Error) => {
      clearTimeout(connecting);
      // After the answer, a broken upload is how a refusal ends.
      if (!answered) reject(error);
    };
    outgoing.on("socket", (socket) =>
      socket.once("connect", () => clearTimeout(connecting)),
    );
    outgoing.on("response", (incoming) => {
      answered = true;
      clearTimeout(connecting);
      received(incoming).then(resolve, reject);
    });
    outgoing.on("error", failed);
    outgoing.flushHeaders();
    pipeline(
      Readable.fromWeb(body as NodeReadableStream<Uint8Array>),
      counted,
      outgoing,
      (error) => error && failed(error),
    );
  });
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
 * Why did a request body break off? The API refuses an upload without a session before reading it
 * and closes the connection, so its 401 is usually lost on the way: ask again, without the body.
 * No answer at all means the API itself is gone, which says nothing about the body's size.
 */
async function askAgain(
  origin: string,
  request: Request,
  env: ProxyEnv,
): Promise<Response | "answered" | "unreachable"> {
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
    return "answered";
  } catch {
    return "unreachable";
  }
}

/** The answer to a request whose body was not all passed on. */
async function brokenBody(
  origin: string,
  request: Request,
  env: ProxyEnv,
): Promise<Response> {
  const upload = request.headers
    .get("content-type")
    ?.startsWith("multipart/");
  const answer = await askAgain(origin, request, env);
  if (answer === "unreachable") return upstreamError(502, UNREACHABLE);
  // Only an upload loses its 401. A sign-in form, say, must not be told to sign in.
  if (answer !== "answered") {
    if (upload) return answer;
    void answer.body?.cancel();
  }
  return upstreamError(502, upload ? UPLOAD_INTERRUPTED : REQUEST_INTERRUPTED);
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

  // The wait for response headers starts once the whole body has been passed on, so this timer
  // cuts no slow upload, and it never covers the response body: event streams stay open. The time
  // to receive a whole request is limited by the web server itself; see `server-preload.mjs`.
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
  if (!request.body) startTimer();

  try {
    const headers = upstreamHeaders(request, env);
    const signal = AbortSignal.any([request.signal, timeout.signal]);
    // Neither follows a redirect.
    const upstream = request.body
      ? await sendBody(
          target,
          method,
          headers,
          request.body,
          signal,
          startTimer,
        )
      : await fetch(target, {
          method,
          headers,
          signal,
          redirect: "manual",
          cache: "no-store",
        });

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
    if (code === WRONG_LENGTH) {
      return upstreamError(502, "The request was cut short.");
    }
    if (request.body && !(code && CONNECT_ERRORS.has(code))) {
      return brokenBody(origin, request, env);
    }
    return upstreamError(502, UNREACHABLE);
  } finally {
    answered = true;
    clearTimeout(timer);
  }
}
