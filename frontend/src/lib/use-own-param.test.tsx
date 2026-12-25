// covers: F-UI-23
import { renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { useOwnParam } from "@/lib/use-own-param";

let params: Record<string, string> = {};
vi.mock("next/navigation", () => ({ useParams: () => params }));

describe("useOwnParam", () => {
  it("keeps the page's own value while another page is open", () => {
    params = { id: "p1" };
    const { result, rerender } = renderHook(() => useOwnParam("id"));
    for (const other of [{ id: "d9" }, {} as Record<string, string>]) {
      params = other;
      rerender();
      expect(result.current).toBe("p1");
    }
  });
});
