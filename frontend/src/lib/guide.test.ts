// covers: F-UI-25, F-UI-26
import { describe, expect, it } from "vitest";

import {
  filterStrategies,
  isStrategyId,
  NO_FILTERS,
  parseCategory,
  toggleCompare,
  type Filters,
  type StrategyRef,
} from "@/lib/guide";
import { CATALOGUE } from "@/test/fixtures/guide";

const ids = (change: Partial<Filters>) =>
  filterStrategies(CATALOGUE, { ...NO_FILTERS, ...change }).map(
    (s) => `${s.category}/${s.id}`,
  );

describe("filterStrategies", () => {
  it("matches text in the name or the summary, in any case", () => {
    expect(ids({ text: "fIxEd-SiZe" })).toEqual(["chunking/fixed"]);
    expect(ids({ text: "  PARAGRAPHS, then " })).toEqual(["chunking/recursive"]);
    expect(ids({ text: "Guidance for" })).toEqual([]);
  });

  it("filters on cost, GPU, LLM and complexity", () => {
    expect(ids({ freeOnly: true })).not.toContain("reranking/contextual");
    expect(ids({ freeOnly: true })).toContain("retrieval/hybrid");
    expect(ids({ noGpu: true })).not.toContain("reranking/cohere");
    expect(ids({ llm: "yes" })).toEqual(["chunking/contextual"]);
    expect(ids({ llm: "no" })).toHaveLength(CATALOGUE.length - 1);
    expect(ids({ complexity: "advanced" })).toEqual(["chunking/contextual"]);
  });

  it("combines filters with AND", () => {
    expect(ids({ text: "contextual", llm: "no" })).toEqual([
      "reranking/contextual",
    ]);
    expect(ids({ text: "contextual", llm: "no", freeOnly: true })).toEqual([]);
  });
});

describe("toggleCompare", () => {
  const ref = (id: string): StrategyRef => ({ category: "chunking", id });

  it("adds and removes", () => {
    const one = toggleCompare([], ref("fixed"));
    expect(one).toEqual({ refs: [ref("fixed")], refused: false });
    expect(toggleCompare(one.refs, ref("fixed")).refs).toEqual([]);
  });

  it("refuses a fourth and leaves the list unchanged", () => {
    const three = [ref("a"), ref("b"), ref("c")];
    expect(toggleCompare(three, ref("d"))).toEqual({
      refs: three,
      refused: true,
    });
    expect(toggleCompare(three, ref("b")).refused).toBe(false);
  });

  it("takes the same id in two categories as two strategies", () => {
    const rerank: StrategyRef = { category: "reranking", id: "contextual" };
    const both = toggleCompare([ref("contextual")], rerank);
    expect(both.refs).toEqual([ref("contextual"), rerank]);
    expect(toggleCompare(both.refs, rerank).refs).toEqual([ref("contextual")]);
  });
});

describe("URL values", () => {
  it("knows the three categories", () => {
    expect(parseCategory("reranking")).toBe("reranking");
    expect(parseCategory("constructor")).toBeNull();
    expect(parseCategory(null)).toBeNull();
  });

  it("refuses an id that could leave its path", () => {
    expect(isStrategyId("cross-encoder")).toBe(true);
    for (const id of ["", ".", "..", "a/b", "a b", "x".repeat(101)]) {
      expect(isStrategyId(id)).toBe(false);
    }
  });
});
