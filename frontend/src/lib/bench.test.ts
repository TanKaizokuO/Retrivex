// covers: X-BEN-03, X-BEN-04
import { describe, expect, it } from "vitest";

import {
  againstText,
  calibrationSentence,
  paretoFront,
  readRunResults,
  signed3,
  sortCells,
  topByMrr,
} from "@/lib/bench";
import { BGE_CALIBRATION, cell } from "@/test/fixtures/bench";

const ids = (cells: { id: string }[]) => cells.map((c) => c.id);

describe("paretoFront", () => {
  it("drops dominated cells and keeps those that trade cost for quality", () => {
    const cells = [
      cell("cheap", 0.5, 0),
      cell("worse", 0.4, 0),
      cell("same-mrr-dearer", 0.5, 0.002),
      cell("best", 0.9, 0.001),
      cell("dearer-worse", 0.8, 0.003),
    ];
    expect(ids(paretoFront(cells))).toEqual(["cheap", "best"]);
  });

  it("keeps every cell of an exact tie", () => {
    const cells = [cell("b", 0.7, 0.001), cell("a", 0.7, 0.001)];
    expect(ids(paretoFront(cells))).toEqual(["a", "b"]);
  });

  it("leaves out unknown costs and failed cells instead of reading them as free", () => {
    const cells = [
      cell("unpriced", 0.99, null),
      cell("failed", 0.99, 0, { status: "failed" }),
      cell("unscored", null, 0),
      cell("priced", 0.5, 0.001),
    ];
    expect(ids(paretoFront(cells))).toEqual(["priced"]);
  });
});

describe("sortCells", () => {
  const cells = [
    cell("d", null, null),
    cell("c", 0.5, 0.002),
    cell("x", 0.99, 0, { status: "failed" }),
    cell("a", 0.5, 0.001),
    cell("b", 0.9, null),
  ];

  it("puts unknown values last in both directions, and failed cells after them", () => {
    expect(ids(sortCells(cells, "mrr", "descending"))).toEqual([
      "b",
      "a",
      "c",
      "d",
      "x",
    ]);
    expect(ids(sortCells(cells, "mrr", "ascending"))).toEqual([
      "a",
      "c",
      "b",
      "d",
      "x",
    ]);
    expect(ids(sortCells(cells, "cost", "ascending"))).toEqual([
      "a",
      "c",
      "b",
      "d",
      "x",
    ]);
    expect(ids(sortCells(cells, "cost", "descending"))).toEqual([
      "c",
      "a",
      "b",
      "d",
      "x",
    ]);
  });

  it("orders ties by id whatever order the cells come in, without changing them", () => {
    const reversed = [...cells].reverse();
    expect(ids(sortCells(reversed, "mrr", "descending"))).toEqual(
      ids(sortCells(cells, "mrr", "descending")),
    );
    expect(cells[0].id).toBe("d");
  });

  it("takes the highest MRR for the hit@k chart", () => {
    expect(ids(topByMrr(cells, 3))).toEqual(["b", "a", "c"]);
  });
});

describe("againstText", () => {
  it("reads a difference of 0.01 or less as no different", () => {
    expect(againstText(0.1, 0.11)).toBe("no different from");
    expect(againstText(0.3, 0.29)).toBe("no different from");
    expect(againstText(0.1, 0.1101)).toBe("better than");
    expect(againstText(0.1101, 0.1)).toBe("worse than");
  });
});

describe("calibrationSentence", () => {
  it("says the recommender does worse than random and the default", () => {
    expect(calibrationSentence(BGE_CALIBRATION, null)).toBe(
      "In-sample, with BAAI/bge-small-en-v1.5, the recommender does worse than a random cell and worse than the fixed default.",
    );
  });

  it("never says it beats the default, even when its in-sample regret is lower", () => {
    const lower = {
      ...BGE_CALIBRATION,
      choices: BGE_CALIBRATION.choices.map((choice) =>
        choice.key === "recommended"
          ? { ...choice, mean_regret: 0.001 }
          : choice,
      ),
    };
    const sentence = calibrationSentence(lower, null);
    expect(sentence).toContain("better than a random cell.");
    expect(sentence).toContain("does not show that it beats the default");
    expect(sentence).not.toMatch(/better than the fixed default/);
  });
});

describe("readRunResults", () => {
  it("refuses another shape and keeps an unknown cost unknown", () => {
    expect(readRunResults(null)).toBeNull();
    expect(readRunResults({ configs: [] })).toBeNull();
    const read = readRunResults({
      environment: {
        embedding_providers: { m: "local" },
        llm_provider: "fake",
      },
      configs: [
        {
          id: "a",
          label: "l",
          status: "ok",
          metrics: { "mrr@10": 1 },
          cost: { per_query_usd: null },
        },
      ],
    });
    expect(read?.cells[0].cost.per_query_usd).toBeNull();
    expect(read?.provenance.embedding_provider).toBe("local");
  });
});

describe("signed3", () => {
  it("signs a difference and does not print a negative zero", () => {
    expect(signed3(0.0846)).toBe("+0.085");
    expect(signed3(-0.0186)).toBe("−0.019");
    expect(signed3(-0.00001)).toBe("+0.000");
  });
});
