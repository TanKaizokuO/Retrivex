// covers: F-UI-51, F-UI-54
import { describe, expect, it } from "vitest";

import type { Vocabulary } from "@/lib/api/types";
import { badgeFor, defaultConfigFor } from "@/lib/smart-defaults";

const defaults = {
  chunk_size: 512,
  overlap: 50,
  top_k: 5,
  alpha: 0.7,
  mmr_lambda: 0.5,
  fetch_k: 20,
  rrf_k: 60,
  embedding_model: "hash-384",
};

const vocabulary = {
  defaults,
  node_types: [
    {
      type: "chunker",
      config_schema: {
        properties: {
          chunk_size: { default: 1 },
          overlap: { default: 1 },
          base_method: { default: "recursive" },
          primary: {},
        },
      },
    },
    {
      type: "retriever",
      config_schema: {
        properties: { top_k: { default: null }, alpha: { default: 0.1 } },
      },
    },
  ],
} as unknown as Vocabulary;

describe("smart defaults", () => {
  it("takes the schema's defaults, with the vocabulary's over them", () => {
    expect(defaultConfigFor("chunker", vocabulary)).toEqual({
      chunk_size: 512,
      overlap: 50,
      base_method: "recursive",
    });
    expect(defaultConfigFor("retriever", vocabulary)).toEqual({
      top_k: null,
      alpha: 0.7,
    });
    expect(defaultConfigFor("generator", vocabulary)).toEqual({});
  });

  it.each(Object.entries(defaults))(
    "badges %s until its value changes",
    (key, value) => {
      const badge = badgeFor(key, value, vocabulary);
      expect(badge?.label).toMatch(/^(Recommended|Auto)$/);
      expect(badge?.reason).toBeTruthy();
      const other = typeof value === "number" ? value + 1 : `${value}-other`;
      expect(badgeFor(key, other, vocabulary)).toBeNull();
    },
  );

  it("says Auto for what is left to the server", () => {
    expect(badgeFor("top_k", null, vocabulary)?.label).toBe("Auto");
    expect(badgeFor("embedding_model", null, vocabulary)?.label).toBe("Auto");
    expect(badgeFor("chunk_size", null, vocabulary)).toBeNull();
    expect(badgeFor("temperature", 0.7, vocabulary)).toBeNull();
  });
});
