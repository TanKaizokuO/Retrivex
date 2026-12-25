// @vitest-environment node
import { NextRequest } from "next/server";
import { unstable_doesMiddlewareMatch } from "next/experimental/testing/server";
import { describe, expect, it } from "vitest";

import { config, proxy } from "./proxy";

const matches = (url: string) => unstable_doesMiddlewareMatch({ config, url });

describe("the matcher", () => {
  it.each([
    "/dashboard",
    "/projects",
    "/projects/1/documents",
    "/analyze",
    "/visualizer",
    "/pipelines/new",
    "/datasets",
  ])("covers %s", (path) => {
    expect(matches(path)).toBe(true);
  });

  it.each([
    "/",
    "/login",
    "/register",
    "/guide",
    "/benchmarks",
    "/api/v1/documents",
    "/api/v1/projects/1/documents",
    "/api/v1/analyze",
    "/api/v1/pipelines",
    "/api/v1/datasets/import",
    "/projectsx",
  ])("leaves %s alone", (path) => {
    expect(matches(path)).toBe(false);
  });
});

describe("the redirect", () => {
  const visit = (path: string, cookie?: string) =>
    proxy(
      new NextRequest(`http://web.test${path}`, {
        headers: cookie ? { cookie } : {},
      }),
    );

  it("sends a signed-out visitor to sign in, keeping the path and query", () => {
    const response = visit("/projects/1?tab=files&q=a%20b");
    const location = new URL(response.headers.get("location")!);
    expect(response.status).toBe(307);
    expect(location.origin).toBe("http://web.test");
    expect(location.pathname).toBe("/login");
    expect([...location.searchParams]).toEqual([
      ["next", "/projects/1?tab=files&q=a%20b"],
    ]);
  });

  it("treats an empty cookie as signed out", () => {
    expect(visit("/dashboard", "retrivex_session=").status).toBe(307);
  });

  it("lets a visitor with a session through", () => {
    const response = visit("/dashboard", "retrivex_session=anything");
    expect(response.headers.get("location")).toBeNull();
    expect(response.headers.get("x-middleware-next")).toBe("1");
  });

  it("accepts the `__Host-` name of a `Secure` cookie", () => {
    const response = visit("/dashboard", "__Host-retrivex_session=anything");
    expect(response.headers.get("x-middleware-next")).toBe("1");
  });
});
