// @vitest-environment node
import { createHash, randomBytes } from "node:crypto";
import http from "node:http";
import net, { type AddressInfo } from "node:net";
import { Readable } from "node:stream";
import {
  afterAll,
  afterEach,
  beforeAll,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";

import {
  proxyRequest,
  REQUEST_INTERRUPTED,
  UPLOAD_INTERRUPTED,
  type ProxyEnv,
} from "./api-proxy";

const WEB = "http://web.test";
const SAME_ORIGIN = { "sec-fetch-site": "same-origin" };

interface Seen {
  method: string;
  url: string;
  headers: http.IncomingHttpHeaders;
  body: Buffer;
}

type Handler = (
  request: http.IncomingMessage,
  response: http.ServerResponse,
) => void;

let server: http.Server;
let origin: string;
let env: ProxyEnv;
let seen: Seen[];
let handler: Handler | null;
let logged: string[];

/** Records the request once its body has arrived and answers `{}`. */
const record: Handler = (request, response) => {
  const chunks: Buffer[] = [];
  request.on("data", (chunk: Buffer) => chunks.push(chunk));
  request.on("end", () => {
    seen.push({
      method: request.method!,
      url: request.url!,
      headers: request.headers,
      body: Buffer.concat(chunks),
    });
    response.writeHead(200, { "content-type": "application/json" });
    response.end("{}");
  });
};

beforeAll(async () => {
  server = http.createServer((request, response) =>
    (handler ?? record)(request, response),
  );
  await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
  origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
});

afterAll(async () => {
  server.closeAllConnections();
  await new Promise((done) => server.close(done));
});

beforeEach(() => {
  env = { RETRIVEX_API_URL: origin };
  seen = [];
  handler = null;
  logged = [];
  vi.spyOn(console, "error").mockImplementation((...args) => {
    logged.push(args.join(" "));
  });
});

// Connections are left open between tests: `fetch` keeps them pooled, and closing them here
// would make the next request fail on a dead socket.
afterEach(() => {
  vi.restoreAllMocks();
});

function call(path: string, init: RequestInit = {}, overrides: ProxyEnv = {}) {
  return proxyRequest(
    new Request(WEB + path, { duplex: "half", ...init } as RequestInit),
    { ...env, ...overrides },
  );
}

async function errorOf(response: Response) {
  const { error } = (await response.json()) as {
    error: { code: string; message: string; request_id: string };
  };
  return error;
}

/** Nothing about the upstream or an internal failure may reach the browser. */
async function expectNoLeak(response: Response) {
  const text = await response.clone().text();
  const headers = JSON.stringify([...response.headers]);
  for (const secret of [
    "127.0.0.1",
    new URL(origin).port,
    "ECONN",
    "fetch",
    "internal.host",
    "Traceback",
  ]) {
    expect(text + headers).not.toContain(secret);
  }
}

describe("the path", () => {
  it("passes the path, query and an encoded slash unchanged", async () => {
    const path = "/api/v1/embeddings/models/BAAI%2Fbge-small?a=1&a=2&q=x%20y";
    expect((await call(path)).status).toBe(200);
    expect(seen[0]!.url).toBe(path);
  });

  it.each([
    "/api/docs",
    "/api/openapi.json",
    "/api/v1",
    "/api/v2/projects",
    "/api/v1/../docs",
    "/api/v1/%2e%2e/docs",
    "/api/v1/%2E./openapi.json",
    "/api/v1/projects/..%2F..%2F..%2Fdocs",
    "/api/v1/projects/%2e%2e%2f%2e%2e%2fdocs",
    "/api/v1/projects/..%5C..%5Cdocs",
    "/api/v1/projects\\..\\..\\docs",
    "/api/v1/projects/%2e%2e",
    "/api/v1/projects/x%00",
    "/api/v1/projects/x%0A",
    "/api/v1/projects/%zz",
  ])("answers 404 itself for %s", async (path) => {
    const response = await call(path);
    expect(response.status).toBe(404);
    expect((await errorOf(response)).code).toBe("NOT_FOUND");
    expect(seen).toHaveLength(0);
  });

  it("takes only the path from a protocol-relative looking request", async () => {
    expect((await call("//evil.test/api/v1/projects")).status).toBe(404);
    expect(seen).toHaveLength(0);
  });

  it("lets a double-encoded dot through, which the API decodes to text", async () => {
    await call("/api/v1/projects/%252e%252e");
    expect(seen[0]!.url).toBe("/api/v1/projects/%252e%252e");
  });
});

describe("request headers", () => {
  it("keeps the allowed ones and drops the rest", async () => {
    await call("/api/v1/projects", {
      headers: {
        accept: "text/plain",
        range: "bytes=0-9",
        "if-none-match": '"abc"',
        "last-event-id": "7",
        "accept-encoding": "gzip, br",
        authorization: "Bearer stolen",
        "proxy-authorization": "Basic x",
        forwarded: "for=1.2.3.4",
        "x-forwarded-for": "1.2.3.4",
        "x-forwarded-host": "evil.test",
        "x-forwarded-proto": "https",
        "x-real-ip": "1.2.3.4",
        "x-request-id": "forged",
        te: "trailers",
        upgrade: "websocket",
        origin: "http://evil.test",
        referer: "http://evil.test/x",
        "user-agent": "browser",
        "x-anything": "1",
      },
    });
    const { headers } = seen[0]!;
    expect(headers).toMatchObject({
      accept: "text/plain",
      range: "bytes=0-9",
      "if-none-match": '"abc"',
      "last-event-id": "7",
      "accept-encoding": "identity",
      host: new URL(origin).host,
    });
    for (const name of [
      "authorization",
      "proxy-authorization",
      "forwarded",
      "x-forwarded-for",
      "x-forwarded-host",
      "x-forwarded-proto",
      "x-real-ip",
      "x-request-id",
      "te",
      "upgrade",
      "origin",
      "referer",
      "x-anything",
    ]) {
      expect(headers[name], name).toBeUndefined();
    }
    expect(headers["user-agent"]).not.toBe("browser");
  });

  it("sends only the session cookie", async () => {
    await call("/api/v1/auth/me", {
      headers: { cookie: "theme=dark; retrivex_session=tok.en=1; other=2" },
    });
    await call("/api/v1/auth/me", {
      headers: { cookie: "theme=dark; xretrivex_session=no" },
    });
    expect(seen[0]!.headers.cookie).toBe("retrivex_session=tok.en=1");
    expect(seen[1]!.headers.cookie).toBeUndefined();
  });

  it("sends no session when two cookies disagree: one of them was planted", async () => {
    await call("/api/v1/auth/me", {
      headers: {
        cookie: "retrivex_session=attacker; theme=dark; retrivex_session=victim",
      },
    });
    await call("/api/v1/auth/me", {
      headers: { cookie: "retrivex_session=same; retrivex_session=same" },
    });
    expect(seen[0]!.headers.cookie).toBeUndefined();
    expect(seen[1]!.headers.cookie).toBe("retrivex_session=same");
  });

  it("keeps the `__Host-` session whatever a sibling plants under the plain name", async () => {
    await call("/api/v1/auth/me", {
      headers: {
        cookie:
          "retrivex_session=attacker; __Host-retrivex_session=victim; retrivex_session=other",
      },
    });
    await call("/api/v1/auth/me", {
      headers: {
        cookie: "retrivex_session=attacker; __Host-retrivex_session=victim",
      },
    });
    expect(seen[0]!.headers.cookie).toBe("__Host-retrivex_session=victim");
    // Both go on: the API reads only the name that matches its own cookie setting.
    expect(seen[1]!.headers.cookie).toBe(
      "__Host-retrivex_session=victim; retrivex_session=attacker",
    );
  });

  it("sends no X-Forwarded-For by default", async () => {
    await call("/api/v1/projects", {
      headers: { "x-forwarded-for": "203.0.113.7" },
    });
    expect(seen[0]!.headers["x-forwarded-for"]).toBeUndefined();
  });

  it.each([
    ["203.0.113.9, 203.0.113.7", "203.0.113.7"],
    ["2001:db8::1", "2001:db8::1"],
    ["203.0.113.9, not-an-ip", undefined],
    ["203.0.113.9,", undefined],
  ])(
    "behind a trusted proxy forwards only the last address of %s",
    async (value, expected) => {
      await call(
        "/api/v1/projects",
        { headers: { "x-forwarded-for": value } },
        { RETRIVEX_WEB_TRUSTED_PROXY: "true" },
      );
      expect(seen[0]!.headers["x-forwarded-for"]).toBe(expected);
    },
  );
});

describe("cross-site requests", () => {
  const post = (headers: Record<string, string>, method = "POST") =>
    call("/api/v1/auth/logout", { method, headers });

  it.each([
    [{ "sec-fetch-site": "same-origin" }],
    [{ "sec-fetch-site": "same-origin", origin: "http://other.test" }],
    [{ origin: "http://web.test", host: "web.test" }],
    [{ origin: "https://web.test", host: "web.test:443" }],
    [{ origin: "http://web.test:3000", host: "WEB.test:3000" }],
  ])("allows %o", async (headers) => {
    expect((await post(headers)).status).toBe(200);
    expect(seen).toHaveLength(1);
  });

  it.each([
    [{}],
    [{ "sec-fetch-site": "cross-site" }],
    [{ "sec-fetch-site": "same-site" }],
    [{ "sec-fetch-site": "none" }],
    [{ "sec-fetch-site": "" }],
    // Sec-Fetch-Site wins over a matching Origin.
    [
      {
        "sec-fetch-site": "cross-site",
        origin: "http://web.test",
        host: "web.test",
      },
    ],
    [{ host: "web.test" }],
    [{ origin: "http://web.test" }],
    [{ origin: "null", host: "web.test" }],
    [{ origin: "http://evil.test", host: "web.test" }],
    [{ origin: "http://web.test.evil.test", host: "web.test" }],
    [{ origin: "http://web.test:3001", host: "web.test:3000" }],
    [{ origin: "http://web.test@evil.test", host: "web.test" }],
    [{ origin: "file://web.test", host: "web.test" }],
  ] as Record<string, string>[][])("refuses %o", async (headers) => {
    const response = await post(headers);
    expect(response.status).toBe(403);
    expect((await errorOf(response)).code).toBe("PERMISSION_DENIED");
    expect(seen).toHaveLength(0);
  });

  it.each(["PUT", "PATCH", "DELETE"])("checks %s too", async (method) => {
    expect((await post({}, method)).status).toBe(403);
    expect((await post(SAME_ORIGIN, method)).status).toBe(200);
  });

  it.each(["GET", "HEAD"])("does not check %s", async (method) => {
    expect((await call("/api/v1/projects", { method })).status).toBe(200);
  });
});

describe("request bodies", () => {
  const big = randomBytes(12 * 1024 * 1024);
  const digest = (data: Buffer) =>
    createHash("sha256").update(data).digest("hex");
  const chunked = (data: Buffer) =>
    new ReadableStream<Uint8Array>({
      start(controller) {
        for (let at = 0; at < data.length; at += 65536) {
          controller.enqueue(data.subarray(at, at + 65536));
        }
        controller.close();
      },
    });

  it.each([
    ["with", true],
    ["without", false],
  ])("passes 12 MB %s Content-Length unchanged", async (_, declared) => {
    const response = await call("/api/v1/documents", {
      method: "POST",
      headers: {
        ...SAME_ORIGIN,
        "content-type": "application/octet-stream",
        ...(declared ? { "content-length": String(big.length) } : {}),
      },
      body: chunked(big),
    });
    expect(response.status).toBe(200);
    const [request] = seen;
    expect(digest(request!.body)).toBe(digest(big));
    expect(request!.headers["content-length"]).toBe(
      declared ? String(big.length) : undefined,
    );
    expect(request!.headers["transfer-encoding"]).toBe(
      declared ? undefined : "chunked",
    );
  });

  it("streams the body: the upstream sees it before the client has finished", async () => {
    let firstChunk: () => void = () => {};
    const arrived = new Promise<void>((resolve) => (firstChunk = resolve));
    handler = (request, response) => {
      request.once("data", () => firstChunk());
      record(request, response);
    };
    let finish: () => void = () => {};
    const pending = call("/api/v1/documents", {
      method: "POST",
      headers: SAME_ORIGIN,
      body: new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(new TextEncoder().encode("first"));
          finish = () => {
            controller.enqueue(new TextEncoder().encode("last"));
            controller.close();
          };
        },
      }),
    });
    await arrived;
    finish();
    expect((await pending).status).toBe(200);
    expect(seen[0]!.body.toString()).toBe("firstlast");
  });

  it("reads an upload only as fast as the API does", async () => {
    const total = 200 * 1024 * 1024;
    const piece = 64 * 1024;
    let taken = 0;
    handler = (request, response) => {
      request.on("data", (chunk: Buffer) => {
        taken += chunk.length;
        request.pause();
        setTimeout(() => request.resume(), 1); // about 60 MB/s
      });
      request.on("end", () => {
        response.writeHead(200, { "content-type": "application/json" });
        response.end("{}");
      });
    };
    function* pieces() {
      for (let at = 0; at < total; at += piece) yield Buffer.alloc(piece, 1);
    }
    let peak = 0;
    const sampling = setInterval(() => {
      peak = Math.max(peak, process.memoryUsage().arrayBuffers);
    }, 20);
    const before = process.memoryUsage().arrayBuffers;
    try {
      // The body as Next gives it: a web stream over a Node stream.
      const response = await call("/api/v1/documents", {
        method: "POST",
        headers: { ...SAME_ORIGIN, "content-length": String(total) },
        body: Readable.from(pieces()) as unknown as BodyInit,
      });
      expect(response.status).toBe(200);
    } finally {
      clearInterval(sampling);
    }
    expect(taken).toBe(total);
    expect(peak - before).toBeLessThan(64 * 1024 * 1024);
  }, 60_000);

  // Node writes no framing for these by itself: the API would read the body as a next request.
  it.each(["DELETE", "PATCH", "PUT"])(
    "frames a %s body that has no Content-Length",
    async (method) => {
      const response = await call("/api/v1/documents/1", {
        method,
        headers: SAME_ORIGIN,
        body: chunked(Buffer.from("GET /smuggled HTTP/1.1\r\n\r\n")),
      });
      expect(response.status).toBe(200);
      expect(seen).toHaveLength(1);
      expect(seen[0]!.headers["transfer-encoding"]).toBe("chunked");
      expect(seen[0]!.body.toString()).toBe(
        "GET /smuggled HTTP/1.1\r\n\r\n",
      );
    },
  );

  it("does not send a body that disagrees with its Content-Length as if complete", async () => {
    const response = await call("/api/v1/documents", {
      method: "POST",
      headers: { ...SAME_ORIGIN, "content-length": "100" },
      body: "short",
    });
    expect(response.status).toBe(502);
    expect(seen).toHaveLength(0);
    await expectNoLeak(response);
  });

  it("passes on the API's refusal of a body that is too large", async () => {
    handler = (request, response) => {
      request.resume();
      request.on("end", () => {
        response.writeHead(413, { "content-type": "application/json" });
        response.end('{"error":{"code":"BAD_REQUEST","message":"too big"}}');
      });
    };
    const response = await call("/api/v1/documents", {
      method: "POST",
      headers: SAME_ORIGIN,
      body: "x".repeat(1000),
    });
    expect(response.status).toBe(413);
    expect((await errorOf(response)).message).toBe("too big");
  });

  it("passes on the API's 408 for an upload that is still being sent", async () => {
    handler = (request, response) => {
      // The API gives up on the body and closes, with most of it not yet read.
      request.once("data", () => {
        response.writeHead(408, {
          "content-type": "application/json",
          connection: "close",
        });
        response.end(
          '{"error":{"code":"BAD_REQUEST","message":"The request body took too long to arrive"}}',
        );
      });
    };
    const response = await call("/api/v1/documents", {
      method: "POST",
      headers: SAME_ORIGIN,
      body: new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(new Uint8Array(65536)); // and then nothing more
        },
      }),
    });
    expect(response.status).toBe(408);
    expect((await errorOf(response)).message).toBe(
      "The request body took too long to arrive",
    );
  });

  /** Drops an upload once it starts; answers the session question with `status`. */
  const dropUploads = (status: number) => {
    const asked: http.IncomingHttpHeaders[] = [];
    handler = (request, response) => {
      if (request.url === "/api/v1/auth/me") {
        asked.push(request.headers);
        response.writeHead(status, { "content-type": "application/json" });
        response.end(
          '{"error":{"code":"AUTHENTICATION_REQUIRED","message":"Sign in"}}',
        );
      } else {
        request.once("data", () => request.socket.destroy());
      }
    };
    return asked;
  };
  const upload = () =>
    call("/api/v1/documents", {
      method: "POST",
      headers: {
        ...SAME_ORIGIN,
        "content-type": "multipart/form-data; boundary=x",
        cookie: "retrivex_session=s; theme=dark",
      },
      body: chunked(big),
    });

  it("names time as a possible reason for an interrupted upload", () => {
    expect(UPLOAD_INTERRUPTED).toMatch(/too long/);
    expect(REQUEST_INTERRUPTED).not.toMatch(/file|upload/i);
  });

  it("says an upload was interrupted when the API drops the connection", async () => {
    dropUploads(200);
    const response = await upload();
    expect(response.status).toBe(502);
    await expectNoLeak(response);
    expect(await errorOf(response)).toMatchObject({
      code: "EXTERNAL_SERVICE_ERROR",
      message: UPLOAD_INTERRUPTED,
    });
  });

  it("gives the 401 when the dropped upload had no valid session", async () => {
    const asked = dropUploads(401);
    const response = await upload();
    expect(response.status).toBe(401);
    expect((await errorOf(response)).code).toBe("AUTHENTICATION_REQUIRED");
    expect(asked).toHaveLength(1);
    expect(asked[0]!.cookie).toBe("retrivex_session=s");
    expect(asked[0]!["content-type"]).toBeUndefined();
    expect(asked[0]!["content-length"]).toBeUndefined();
  });

  const json = () =>
    call("/api/v1/auth/login", {
      method: "POST",
      headers: { ...SAME_ORIGIN, "content-type": "application/json" },
      body: chunked(big),
    });

  it.each([200, 401])(
    "says nothing about a file when a JSON request is cut (session %i)",
    async (status) => {
      dropUploads(status);
      const response = await json();
      expect(response.status).toBe(502);
      await expectNoLeak(response);
      const { message } = await errorOf(response);
      expect(message).toBe(REQUEST_INTERRUPTED);
      expect(message).not.toMatch(/file|upload/i);
    },
  );

  it.each([
    ["an upload", "multipart/form-data; boundary=x"],
    ["a JSON request", "application/json"],
  ])(
    "says the API could not be reached when it dies during %s",
    async (_, type) => {
      const dying = http.createServer((request) => {
        request.once("data", () => {
          dying.close();
          dying.closeAllConnections();
        });
      });
      await new Promise<void>((done) => dying.listen(0, "127.0.0.1", done));
      const { port } = dying.address() as AddressInfo;
      const response = await call(
        "/api/v1/documents",
        {
          method: "POST",
          headers: { ...SAME_ORIGIN, "content-type": type },
          body: chunked(big),
        },
        { RETRIVEX_API_URL: `http://127.0.0.1:${port}` },
      );
      expect(response.status).toBe(502);
      expect((await errorOf(response)).message).toBe(
        "The API could not be reached.",
      );
    },
  );
});

describe("responses", () => {
  it("keeps the allowed headers, both cookies and the status", async () => {
    handler = (_request, response) => {
      response.writeHead(201, {
        "content-type": "application/json",
        "content-disposition": 'attachment; filename="a.txt"',
        etag: '"v1"',
        "cache-control": "max-age=60",
        "retry-after": "3",
        "x-request-id": "req-1",
        "set-cookie": [
          "retrivex_session=a; HttpOnly; Path=/; SameSite=lax",
          "other=b; Path=/; Expires=Wed, 21 Oct 2026 07:28:00 GMT",
        ],
        server: "internal.host",
        via: "internal.host",
        "x-powered-by": "internal.host",
        "access-control-allow-origin": "*",
        location: "http://internal.host/x",
      });
      response.end("{}");
    };
    const response = await call("/api/v1/projects");
    expect(response.status).toBe(201);
    expect(response.headers.getSetCookie()).toEqual([
      "retrivex_session=a; HttpOnly; Path=/; SameSite=lax",
      "other=b; Path=/; Expires=Wed, 21 Oct 2026 07:28:00 GMT",
    ]);
    expect(Object.fromEntries(response.headers)).toMatchObject({
      "content-disposition": 'attachment; filename="a.txt"',
      etag: '"v1"',
      "cache-control": "max-age=60",
      "retry-after": "3",
      "x-request-id": "req-1",
      "x-content-type-options": "nosniff",
    });
    for (const name of [
      "server",
      "via",
      "x-powered-by",
      "access-control-allow-origin",
      "location",
    ]) {
      expect(response.headers.get(name), name).toBeNull();
    }
    await expectNoLeak(response);
  });

  it("marks an answer without Cache-Control as private", async () => {
    const response = await call("/api/v1/projects");
    expect(response.headers.get("cache-control")).toBe("private, no-cache");
  });

  it.each([204, 304])("answers %i without a body", async (status) => {
    handler = (_request, response) => {
      response.writeHead(status);
      response.end();
    };
    const response = await call("/api/v1/projects");
    expect(response.status).toBe(status);
    expect(response.body).toBeNull();
  });

  it("answers HEAD with the headers only", async () => {
    handler = (request, response) => {
      response.writeHead(200, { "content-length": "42" });
      response.end();
      seen.push({
        method: request.method!,
        url: request.url!,
        headers: request.headers,
        body: Buffer.alloc(0),
      });
    };
    const response = await call("/api/v1/projects", { method: "HEAD" });
    expect(seen[0]!.method).toBe("HEAD");
    expect(response.headers.get("content-length")).toBe("42");
    expect(response.body).toBeNull();
  });

  it.each([301, 302, 303, 307, 308])(
    "turns an upstream %i into 502 without its Location",
    async (status) => {
      handler = (_request, response) => {
        response.writeHead(status, { location: `${origin}/api/v1/next` });
        response.end();
      };
      const response = await call("/api/v1/projects");
      expect(response.status).toBe(502);
      expect(response.headers.get("location")).toBeNull();
      await expectNoLeak(response);
      expect((await errorOf(response)).code).toBe("EXTERNAL_SERVICE_ERROR");
    },
  );

  it("replaces a server error that is not the API's envelope", async () => {
    handler = (_request, response) => {
      response.writeHead(503, { "content-type": "text/html" });
      response.end("<h1>Traceback at internal.host</h1>");
    };
    const response = await call("/api/v1/projects");
    expect(response.status).toBe(503);
    await expectNoLeak(response);
    expect((await errorOf(response)).code).toBe("EXTERNAL_SERVICE_ERROR");
  });

  it("passes the API's own server error on", async () => {
    handler = (_request, response) => {
      response.writeHead(500, { "content-type": "application/json" });
      response.end('{"error":{"code":"INTERNAL_ERROR","message":"generic"}}');
    };
    const response = await call("/api/v1/projects");
    expect(response.status).toBe(500);
    expect((await errorOf(response)).code).toBe("INTERNAL_ERROR");
  });
});

describe("event streams", () => {
  const stream = (onClose: () => void = () => {}) => {
    let response!: http.ServerResponse;
    handler = (_request, outgoing) => {
      response = outgoing;
      outgoing.on("close", onClose);
      outgoing.writeHead(200, {
        "content-type": "text/event-stream; charset=utf-8",
        "cache-control": "no-cache",
      });
      outgoing.write('event: progress\ndata: {"progress":1}\n\n');
    };
    return () => response;
  };

  it("delivers the first event while the upstream is still open", async () => {
    const upstream = stream();
    const response = await call("/api/v1/jobs/1/events");
    expect(response.headers.get("cache-control")).toBe(
      "no-cache, no-transform",
    );
    expect(response.headers.get("x-accel-buffering")).toBe("no");
    const reader = response.body!.getReader();
    const first = await reader.read();
    expect(new TextDecoder().decode(first.value)).toContain("event: progress");
    expect(upstream().writableEnded).toBe(false);
    upstream().end("event: completed\ndata: {}\n\n");
    const second = await reader.read();
    expect(new TextDecoder().decode(second.value)).toContain("completed");
    expect((await reader.read()).done).toBe(true);
  });

  it("closes the upstream when the client aborts", async () => {
    let closed = false;
    stream(() => (closed = true));
    const controller = new AbortController();
    const response = await call("/api/v1/jobs/1/events", {
      signal: controller.signal,
    });
    await response.body!.getReader().read();
    controller.abort();
    await vi.waitFor(() => expect(closed).toBe(true));
  });

  it("closes the upstream when the reader cancels the body", async () => {
    let closed = false;
    stream(() => (closed = true));
    const response = await call("/api/v1/jobs/1/events");
    await response.body!.cancel();
    await vi.waitFor(() => expect(closed).toBe(true));
  });

  it("closes the upstream when the client leaves before the answer", async () => {
    let closed = false;
    let received: () => void = () => {};
    const arrived = new Promise<void>((resolve) => (received = resolve));
    handler = (_request, response) => {
      response.on("close", () => (closed = true));
      received();
    };
    const controller = new AbortController();
    const pending = call("/api/v1/projects", { signal: controller.signal });
    await arrived;
    controller.abort();
    expect((await pending).status).toBe(499);
    await vi.waitFor(() => expect(closed).toBe(true));
  });
});

describe("a failing upstream", () => {
  const closedPort = async () => {
    const probe = net.createServer();
    await new Promise<void>((done) => probe.listen(0, "127.0.0.1", done));
    const { port } = probe.address() as AddressInfo;
    await new Promise((done) => probe.close(done));
    return port;
  };

  it.each([
    ["GET", undefined],
    ["POST", "multipart/form-data; boundary=x"],
  ])(
    "gives 502 for %s when nothing is listening",
    async (method, contentType) => {
      const port = await closedPort();
      const response = await call(
        "/api/v1/documents?secret=1",
        {
          method,
          headers: {
            ...SAME_ORIGIN,
            ...(contentType ? { "content-type": contentType } : {}),
            cookie: "retrivex_session=private",
          },
          body: method === "POST" ? "private-body" : undefined,
        },
        { RETRIVEX_API_URL: `http://127.0.0.1:${port}` },
      );
      expect(response.status).toBe(502);
      expect(await response.clone().text()).not.toContain(String(port));
      await expectNoLeak(response);
      expect(await errorOf(response)).toMatchObject({
        code: "EXTERNAL_SERVICE_ERROR",
        message: "The API could not be reached.",
      });
      expect(logged.join("\n")).toContain("ECONNREFUSED");
      expect(logged.join("\n")).not.toMatch(/secret|private/);
    },
  );

  it("gives 504 when the answer does not start in time", async () => {
    handler = () => {};
    const response = await call(
      "/api/v1/projects",
      {},
      { RETRIVEX_WEB_API_TIMEOUT_SECONDS: "0.2" },
    );
    expect(response.status).toBe(504);
    expect((await errorOf(response)).code).toBe("EXTERNAL_SERVICE_ERROR");
  });

  it("does not time a slow upload or a long stream", async () => {
    handler = (request, response) => {
      request.resume();
      request.on("end", () => {
        response.writeHead(200, { "content-type": "text/event-stream" });
        response.write("data: 1\n\n");
        setTimeout(() => response.end("data: 2\n\n"), 400);
      });
    };
    const response = await call(
      "/api/v1/documents",
      {
        method: "POST",
        headers: SAME_ORIGIN,
        body: new ReadableStream<Uint8Array>({
          start(controller) {
            setTimeout(() => {
              controller.enqueue(new Uint8Array([1]));
              controller.close();
            }, 400);
          },
        }),
      },
      { RETRIVEX_WEB_API_TIMEOUT_SECONDS: "0.2" },
    );
    expect(response.status).toBe(200);
    expect(await response.text()).toBe("data: 1\n\ndata: 2\n\n");
  });

  it.each([
    "ftp://internal.host",
    "http://user:pass@internal.host",
    "http://internal.host/base",
    "http://internal.host?x=1",
    "http://internal.host#x",
    "internal.host:8000",
    "not a url",
  ])("gives 502 for the setting %s", async (value) => {
    const response = await call(
      "/api/v1/projects",
      {},
      { RETRIVEX_API_URL: value },
    );
    expect(response.status).toBe(502);
    await expectNoLeak(response);
    expect(seen).toHaveLength(0);
  });

  it("accepts a trailing slash on the setting", async () => {
    const response = await call(
      "/api/v1/projects",
      {},
      { RETRIVEX_API_URL: `${origin}/` },
    );
    expect(response.status).toBe(200);
  });

  it("reads the setting on every request", async () => {
    const changing: Record<string, string> = { RETRIVEX_API_URL: "nonsense" };
    const request = () => new Request(`${WEB}/api/v1/projects`);
    expect((await proxyRequest(request(), changing)).status).toBe(502);
    changing.RETRIVEX_API_URL = origin;
    expect((await proxyRequest(request(), changing)).status).toBe(200);
  });
});
