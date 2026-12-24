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
});
