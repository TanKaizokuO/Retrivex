// covers: F-CST-04, F-UI-41
import { describe, expect, it } from "vitest";

import { costChip, partRows, totalRows } from "@/lib/cost-view";
import { estimate } from "@/test/fixtures/cost";

describe("costChip", () => {
  it.each([
    [0.0099, "ok"],
    [0.01, "warn"],
    [0.05, "warn"],
    [0.051, "danger"],
  ])("colours %f per query %s", (per_query, tone) => {
    expect(costChip(estimate({ per_query }), []).tone).toBe(tone);
  });

  it("names a missing price, and never shows zero for it", () => {
    const none = estimate({ status: "unpriced", per_query: null });
    expect(costChip(none, [{ code: "cost_unpriced" }]).label).toBe(
      "No price for this model",
    );
    expect(costChip(none, []).label).toBe("No cost estimate");
  });
});

it("names the parts of the breakdown", () => {
  expect(partRows({ generation: 0.002, something_new: 0 })).toEqual([
    ["Writing the answer", "$0.002"],
    ["something new", "$0.00"],
  ]);
  expect(partRows(null)).toEqual([]);
});

it("asks for documents instead of pricing none at zero", () => {
  const rows = totalRows(estimate({ doc_char_count: 0, ingestion: 0 }));
  expect(rows[0][1]).toBe("Attach documents to estimate");
  expect(rows[1][1]).toBe("$2.00");
  expect(rows[2][1]).toBe("Attach documents to estimate");
});
