// covers: F-UI-42
import { describe, expect, it } from "vitest";

import {
  addTechnique,
  canDrop,
  removeTechnique,
  setPrimaryTechnique,
  techniqueList,
  toggleTechnique,
  withPrimary,
  type Config,
} from "@/lib/technique-ops";

const context = { defaultPrimary: "hybrid" };
const reranker = { defaultPrimary: "bm25", reranker: true };
const row = (id: string, enabled = true) => ({
  id,
  enabled,
  confidence: 0.5,
  reasoning: "because",
});

/** The primary is in the list and enabled. */
function sound(config: Config) {
  const { primary, rows } = techniqueList(config, context);
  expect(rows.find((r) => r.id === primary)?.enabled).toBe(true);
}

describe("technique operations", () => {
  it("reads an empty config as the server's default alone", () => {
    expect(techniqueList({}, context)).toEqual({
      primary: "hybrid",
      rows: [{ id: "hybrid", enabled: true, confidence: 0, reasoning: "" }],
    });
  });

  it("adds an enabled technique with confidence 0, once", () => {
    const config = addTechnique({ alpha: 0.2, other: 1 }, "mmr", context);
    expect(config).toMatchObject({ alpha: 0.2, other: 1, primary: "hybrid" });
    expect(techniqueList(config, context).rows.map((r) => r.id)).toEqual([
      "hybrid",
      "mmr",
    ]);
    expect(addTechnique(config, "mmr", context)).toBe(config);
  });

  it("never disables or removes the last enabled one", () => {
    const config = { primary: "a", techniques: [row("a"), row("b", false)] };
    expect(canDrop(config, "a", context)).toBe(false);
    expect(toggleTechnique(config, "a", context)).toBe(config);
    expect(removeTechnique(config, "a", context)).toBe(config);
    sound(removeTechnique(config, "b", context));
  });

  it("promotes the next enabled one when the primary goes", () => {
    const config = {
      primary: "b",
      techniques: [row("a"), row("b"), row("c", false), row("d")],
    };
    const off = toggleTechnique(config, "b", context);
    expect(off.primary).toBe("d");
    sound(off);
    const gone = removeTechnique(config, "b", context);
    expect(gone.primary).toBe("d");
    sound(gone);
    // Nothing after it: the first enabled.
    expect(removeTechnique(gone, "d", context).primary).toBe("a");
  });

  it("enables a disabled technique that is starred", () => {
    const config = { primary: "a", techniques: [row("a"), row("b", false)] };
    const next = setPrimaryTechnique(config, "b", context);
    expect(next.primary).toBe("b");
    sound(next);
    expect(setPrimaryTechnique(config, "z", context)).toBe(config);
  });

  it("resets a reranker's model and parameters with its primary only", () => {
    const config = {
      primary: "bm25",
      model: "m",
      parameters: { k: 1 },
      techniques: [row("bm25"), row("rrf")],
    };
    expect(setPrimaryTechnique(config, "rrf", reranker)).toMatchObject({
      model: null,
      parameters: {},
    });
    expect(removeTechnique(config, "bm25", reranker)).toMatchObject({
      primary: "rrf",
      model: null,
      parameters: {},
    });
    expect(removeTechnique(config, "rrf", reranker)).toMatchObject({
      model: "m",
      parameters: { k: 1 },
    });
    expect(setPrimaryTechnique(config, "rrf", context)).toMatchObject({
      model: "m",
    });
  });
});

describe("a primary that rewrites the question itself (review F3a)", () => {
  const rows = [row("hybrid"), row("multi_query")];
  const config = { primary: "hybrid", techniques: rows, augmentation: "hyde" };

  it.each([
    ["starring it", setPrimaryTechnique(config, "multi_query", context)],
    ["choosing it", withPrimary(config, "multi_query", context)],
    ["unticking the primary", toggleTechnique(config, "hybrid", context)],
    ["removing the primary", removeTechnique(config, "hybrid", context)],
  ])("drops the added rewrite on %s", (_, next) => {
    expect(next).toMatchObject({
      primary: "multi_query",
      augmentation: null,
    });
  });

  it("keeps a rewrite that is its own, and one a list change does not touch", () => {
    const same = { ...config, augmentation: "multi_query" };
    expect(
      setPrimaryTechnique(same, "multi_query", context).augmentation,
    ).toBe("multi_query");
    expect(addTechnique(config, "mmr", context).augmentation).toBe("hyde");
  });
});
