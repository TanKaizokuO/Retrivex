// @vitest-environment node
import { describe, expect, it, vi } from "vitest";

import { proxyRequest } from "@/server/api-proxy";

import * as route from "./route";

vi.mock("@/server/api-proxy", () => ({
  proxyRequest: vi.fn(async () => new Response("proxied")),
}));

describe("the /api/v1 route", () => {
  it("hands every exported method to the proxy and exports no others", async () => {
    const methods = ["DELETE", "GET", "HEAD", "PATCH", "POST", "PUT"] as const;
    expect(Object.keys(route).sort()).toEqual([...methods]);
    for (const method of methods) {
      const request = new Request("http://web.test/api/v1/x", { method });
      expect(await (await route[method](request)).text()).toBe("proxied");
      expect(proxyRequest).toHaveBeenLastCalledWith(request);
    }
  });
});
