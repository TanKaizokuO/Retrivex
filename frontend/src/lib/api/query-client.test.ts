import { MutationObserver } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";

import { $api } from "./client";

import { toast } from "@/components/ui/toast";

import { ApiError } from "./errors";
import { getQueryClient, makeQueryClient, shouldRetry } from "./query-client";

vi.mock("@/components/ui/toast", () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

const failing = (status: number, code: string, method: string | null = "GET") =>
  new ApiError({ status, code, message: code, method });

afterEach(() => {
  vi.clearAllMocks();
  window.history.replaceState(null, "", "/");
});

async function runQuery(error: ApiError, meta?: { anonymous?: boolean }) {
  const navigate = vi.fn();
  const client = makeQueryClient({ navigate });
  await client
    .fetchQuery({
      queryKey: ["q"],
      queryFn: () => Promise.reject(error),
      retry: false,
      meta,
    })
    .catch(() => {});
  return navigate;
}

async function runMutation(
  error: Error,
  meta?: { anonymous?: boolean; silent?: boolean },
) {
  const navigate = vi.fn();
  const mutationFn = vi.fn(() => Promise.reject(error));
  const observer = new MutationObserver(makeQueryClient({ navigate }), {
    mutationFn,
    meta,
  });
  await observer.mutate().catch(() => {});
  return { navigate, mutationFn };
}

describe("retries", () => {
  it.each([
    [0, "NETWORK"],
    [502, "EXTERNAL_SERVICE_ERROR"],
    [503, "DATABASE_ERROR"],
    [504, "EXTERNAL_SERVICE_ERROR"],
  ])("retries %i %s twice", (status, code) => {
    expect(shouldRetry(0, failing(status, code))).toBe(true);
    expect(shouldRetry(1, failing(status, code))).toBe(true);
    expect(shouldRetry(2, failing(status, code))).toBe(false);
  });

  it.each([400, 401, 404, 422, 429, 500])("does not retry %i", (status) => {
    expect(shouldRetry(0, failing(status, "X"))).toBe(false);
  });

  it.each(["POST", "PUT", "PATCH", "DELETE", null])(
    "does not retry the method %s",
    (method) => {
      expect(shouldRetry(0, failing(504, "X", method))).toBe(false);
      expect(shouldRetry(0, failing(0, "NETWORK", method))).toBe(false);
    },
  );

  it.each([
    ["post", "/api/v1/auth/logout", 1],
    ["get", "/api/v1/auth/me", 3],
  ] as const)("sends a %s query's request %s %i times on 504", async (...args) => {
    const [method, path, times] = args;
    const fetchMock = vi.fn(async () => new Response("", { status: 504 }));
    vi.stubGlobal("fetch", fetchMock);
    const options =
      method === "post"
        ? $api.queryOptions("post", path as "/api/v1/auth/logout")
        : $api.queryOptions("get", path as "/api/v1/auth/me");
    await expect(
      makeQueryClient().fetchQuery({ ...options, retryDelay: 0 } as never),
    ).rejects.toMatchObject({ status: 504 });
    expect(fetchMock).toHaveBeenCalledTimes(times);
    vi.unstubAllGlobals();
  });

  it("never retries a mutation", async () => {
    const { mutationFn } = await runMutation(failing(503, "DATABASE_ERROR"));
    expect(mutationFn).toHaveBeenCalledTimes(1);
  });
});

describe("a 401", () => {
  const signedOut = failing(401, "AUTHENTICATION_REQUIRED");

  it("leaves for the login page and comes back afterwards", async () => {
    window.history.replaceState(null, "", "/projects/1?tab=a");
    const navigate = await runQuery(signedOut);
    expect(navigate).toHaveBeenCalledWith(
      "/login?next=%2Fprojects%2F1%3Ftab%3Da",
    );
    const mutation = await runMutation(failing(401, "TOKEN_EXPIRED"));
    expect(mutation.navigate).toHaveBeenCalledTimes(1);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("stays for a wrong password, an anonymous request or on the login page", async () => {
    window.history.replaceState(null, "", "/projects");
    expect(
      await runQuery(failing(401, "INVALID_CREDENTIALS")),
    ).not.toHaveBeenCalled();
    expect(
      await runQuery(signedOut, { anonymous: true }),
    ).not.toHaveBeenCalled();
    window.history.replaceState(null, "", "/login?next=%2Fx");
    expect(await runQuery(signedOut)).not.toHaveBeenCalled();
  });
});

describe("toasts", () => {
  it("shows a mutation's error", async () => {
    await runMutation(failing(409, "ALREADY_EXISTS"));
    expect(toast.error).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ code: "ALREADY_EXISTS" }),
    );
  });

  it("stays quiet for a silent mutation, an abort and a query", async () => {
    await runMutation(failing(409, "ALREADY_EXISTS"), { silent: true });
    await runMutation(new DOMException("x", "AbortError"));
    await runQuery(failing(500, "INTERNAL_ERROR"));
    expect(toast.error).not.toHaveBeenCalled();
  });
});

describe("getQueryClient", () => {
  it("keeps one client in the browser", () => {
    expect(getQueryClient()).toBe(getQueryClient());
  });
});
