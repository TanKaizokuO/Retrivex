import { afterEach, describe, expect, it, vi } from "vitest";

import { api, ApiError } from "./client";

const fetchMock = vi.fn<(request: Request) => Promise<Response>>();
vi.stubGlobal("fetch", fetchMock);

afterEach(() => fetchMock.mockReset());

const failure = () =>
  api.GET("/api/v1/auth/me").then(
    () => {
      throw new Error("expected a failure");
    },
    (error: unknown) => error,
  );

describe("the client", () => {
  it("asks the page's own origin", async () => {
    fetchMock.mockResolvedValue(Response.json({ id: "1" }));
    const { data } = await api.GET("/api/v1/auth/me");
    expect(data).toEqual({ id: "1" });
    expect(fetchMock.mock.calls[0]![0].url).toBe(
      `${window.location.origin}/api/v1/auth/me`,
    );
  });

  it("throws the envelope as an ApiError", async () => {
    fetchMock.mockResolvedValue(
      Response.json(
        {
          error: {
            code: "RATE_LIMIT_EXCEEDED",
            message: "Too many attempts",
            request_id: "req-9",
            details: { limit: 20 },
          },
        },
        { status: 429, headers: { "retry-after": "12" } },
      ),
    );
    const error = await failure();
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      status: 429,
      code: "RATE_LIMIT_EXCEEDED",
      message: "Too many attempts",
      requestId: "req-9",
      details: { limit: 20 },
      retryAfter: 12,
    });
  });

  it.each([
    ["<html>Bad gateway at internal.host</html>"],
    [""],
    ['{"detail":[]}'],
    ["null"],
  ])("gives a generic message for the body %j", async (body) => {
    fetchMock.mockResolvedValue(
      new Response(body, {
        status: 502,
        headers: { "x-request-id": "req-2" },
      }),
    );
    expect(await failure()).toMatchObject({
      status: 502,
      code: "UNKNOWN",
      message: "The request failed (HTTP 502).",
      requestId: "req-2",
      retryAfter: null,
    });
  });

  it("turns a failed request into NETWORK", async () => {
    fetchMock.mockRejectedValue(new TypeError("fetch failed"));
    const error = await failure();
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 0, code: "NETWORK" });
  });

  it("passes an abort through unchanged", async () => {
    const abort = new DOMException("aborted", "AbortError");
    fetchMock.mockRejectedValue(abort);
    expect(await failure()).toBe(abort);
  });

  it("notes the method on the error", async () => {
    fetchMock.mockResolvedValueOnce(new Response("", { status: 503 }));
    expect(await failure()).toMatchObject({ method: "GET" });
    fetchMock.mockRejectedValueOnce(new TypeError("fetch failed"));
    await expect(api.POST("/api/v1/auth/logout")).rejects.toMatchObject({
      code: "NETWORK",
      method: "POST",
    });
  });
});

/** A 200 whose body gives one chunk and then fails with `error`. */
function cut(error: unknown) {
  let pulls = 0;
  return new Response(
    new ReadableStream<Uint8Array>({
      pull(controller) {
        if (pulls++ === 0) {
          controller.enqueue(new TextEncoder().encode('{"id":'));
        } else {
          controller.error(error);
        }
      },
    }),
    { headers: { "content-type": "application/json" } },
  );
}

/** A 200 whose body never ends. */
const endless = (type: string) =>
  new Response(new ReadableStream<Uint8Array>({ start() {} }), {
    headers: { "content-type": type },
  });

describe("a successful answer", () => {
  it("that is cut in the middle is a network error", async () => {
    fetchMock.mockResolvedValue(cut(new TypeError("network error")));
    const error = await failure();
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 0, code: "NETWORK", method: "GET" });
  });

  it("keeps an abort during the body an abort", async () => {
    const abort = new DOMException("aborted", "AbortError");
    fetchMock.mockResolvedValue(cut(abort));
    expect(await failure()).toBe(abort);
  });

  it("that is not JSON is an ApiError", async () => {
    fetchMock.mockResolvedValue(
      new Response("<html>internal.host</html>", {
        headers: { "x-request-id": "req-3" },
      }),
    );
    const error = await failure();
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      status: 200,
      code: "UNKNOWN",
      requestId: "req-3",
    });
    expect((error as ApiError).message).not.toContain("internal.host");
  });

  it("that is empty has no data", async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }));
    expect((await api.GET("/api/v1/auth/me")).data).toBeUndefined();
    fetchMock.mockResolvedValue(new Response(""));
    expect((await api.GET("/api/v1/auth/me")).data).toBeUndefined();
  });

  it("is not read ahead for a download or an event stream", async () => {
    fetchMock.mockResolvedValueOnce(endless("application/json"));
    const download = await api.GET("/api/v1/auth/me", { parseAs: "stream" });
    expect(download.data).toBeInstanceOf(ReadableStream);
    fetchMock.mockResolvedValueOnce(endless("text/event-stream"));
    const events = await api.GET("/api/v1/auth/me", { parseAs: "stream" });
    expect(events.data).toBeInstanceOf(ReadableStream);
  });
});
