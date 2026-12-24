import { describe, expect, it } from "vitest";

import { safeNext } from "./safe-next";

const ORIGIN = "http://web.test";

describe("safeNext", () => {
  it.each([
    "/dashboard",
    "/projects/1?tab=files#top",
    "/search?q=https%3A%2F%2Fevil.test",
  ])("keeps the path %s", (next) => {
    expect(safeNext(next, ORIGIN)).toBe(next);
  });

  it.each([
    null,
    undefined,
    "",
    "dashboard",
    "//evil.test",
    "///evil.test",
    "/\\evil.test",
    "\\\\evil.test",
    "/\t/evil.test",
    "/\n/evil.test",
    "/\r//evil.test",
    "http://evil.test/x",
    "http://web.test/x",
    "https:evil.test",
    "javascript:alert(1)",
    "%2F%2Fevil.test",
    "%2Fdashboard",
    " //evil.test",
    "/..//evil.test",
    "/.//evil.test",
    "/%2e%2e//evil.test",
  ])("gives the dashboard for %j", (next) => {
    expect(safeNext(next, ORIGIN)).toBe("/dashboard");
  });

  it.each(["/%2F%2Fevil.test", "/%5Cevil.test", "/@evil.test"])(
    "keeps %s on this origin",
    (next) => {
      const result = safeNext(next, ORIGIN);
      expect(new URL(result, ORIGIN).origin).toBe(ORIGIN);
      expect(result.startsWith("//")).toBe(false);
    },
  );

  it("handles the value as a query string decodes it", () => {
    for (const query of [
      "next=%2F%2Fevil.test",
      "next=%2F%5Cevil.test",
      "next=%2F%09%2Fevil.test",
      "next=https%3A%2F%2Fevil.test",
    ]) {
      const next = new URLSearchParams(query).get("next");
      expect(safeNext(next, ORIGIN)).toBe("/dashboard");
    }
  });
});
