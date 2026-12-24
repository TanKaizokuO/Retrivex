// covers: F-UI-30
import { describe, expect, it } from "vitest";

import {
  chunkers,
  configFor,
  defaultForm,
  formFromConfig,
  needsModel,
  parseVisualizerParams,
  validateChunkConfig,
  visualizerUrl,
} from "@/lib/chunk-config";
import { DOC, vocabulary } from "@/test/fixtures/visualizer";

const form = (over: Partial<ReturnType<typeof defaultForm>> = {}) => ({
  ...defaultForm(vocabulary),
  ...over,
});

describe("the methods", () => {
  it("are the nine chunkers, without the recommender's names", () => {
    expect(chunkers(vocabulary).map((t) => t.id)).toEqual([
      "fixed",
      "sentence",
      "paragraph",
      "recursive",
      "heading_based",
      "code_aware",
      "sentence_window",
      "semantic",
      "contextual",
    ]);
  });
});

describe("configFor", () => {
  it("sends only the settings the method reads", () => {
    expect(configFor("recursive", form(), vocabulary)).toEqual({
      method: "recursive",
      chunk_size: 512,
      overlap: 50,
    });
    expect(configFor("sentence_window", form(), vocabulary)).toEqual({
      method: "sentence_window",
      chunk_size: 512,
      window_size: 0,
      window_overlap: 0,
    });
    expect(configFor("semantic", form(), vocabulary)).toEqual({
      method: "semantic",
      chunk_size: 512,
      min_chunk_size: 100,
      threshold_percentile: 90,
      window_size: 0,
    });
    expect(configFor("contextual", form(), vocabulary)).toEqual({
      method: "contextual",
      base_method: "recursive",
      chunk_size: 512,
      overlap: 50,
    });
  });

  it("turns the overlap off where the default would be refused", () => {
    const small = form({ chunk_size: "64" });
    expect(configFor("semantic", small, vocabulary)).toMatchObject({
      overlap: 0,
    });
  });

  it("does not turn an empty field into 0", () => {
    const empty = form({ overlap: "" });
    expect(configFor("recursive", empty, vocabulary).overlap).toBeNaN();
  });
});

describe("validateChunkConfig", () => {
  const check = (over: Partial<ReturnType<typeof defaultForm>>) =>
    validateChunkConfig(form(over), vocabulary);

  it("takes an overlap of at most half the size", () => {
    expect(check({ chunk_size: "200", overlap: "100" })).toEqual({});
    expect(check({ chunk_size: "200", overlap: "101" })).toEqual({
      overlap: "Use at most half the size (100)",
    });
    expect(check({ chunk_size: "200", overlap: "200" }).overlap).toBeDefined();
  });

  it("checks the ranges of the listed settings only", () => {
    expect(check({ chunk_size: "31" }).chunk_size).toBeDefined();
    expect(check({ chunk_size: "" }).chunk_size).toBeDefined();
    expect(check({ threshold_percentile: "101" })).toEqual({});
    expect(
      check({ method: "semantic", threshold_percentile: "101" }),
    ).toHaveProperty("threshold_percentile");
    expect(check({ method: "semantic", min_chunk_size: "9" })).toHaveProperty(
      "min_chunk_size",
    );
  });

  it("takes a window overlap of at most half the window, 3 by default", () => {
    const window = { method: "sentence_window", window_size: "0" };
    expect(check({ ...window, window_overlap: "1" })).toEqual({});
    expect(check({ ...window, window_overlap: "2" })).toEqual({
      window_overlap: "Use at most half the window (1)",
    });
  });

  it("finds the same in a config made elsewhere", () => {
    const made = formFromConfig(
      { method: "recursive", chunk_size: 100, overlap: 60 },
      vocabulary,
    );
    expect(validateChunkConfig(made, vocabulary)).toHaveProperty("overlap");
  });
});

it("knows which configs may call a model", () => {
  expect(needsModel(vocabulary, { method: "recursive" })).toBe(false);
  expect(needsModel(vocabulary, { method: "semantic" })).toBe(true);
  expect(needsModel(vocabulary, { method: "contextual" })).toBe(true);
});

describe("parseVisualizerParams", () => {
  const methods = ["recursive", "semantic"];
  const parse = (query: string) =>
    parseVisualizerParams(new URLSearchParams(query), methods);

  it("reads a good link", () => {
    expect(
      parse(`documentId=${DOC}&method=semantic&size=256&overlap=0&autorun=1`),
    ).toEqual({
      documentId: DOC,
      method: "semantic",
      size: 256,
      overlap: 0,
      autorun: true,
      problems: [],
    });
  });

  it("falls back on every bad value and says so without repeating it", () => {
    const params = parse(
      "documentId=../etc&method=<script>&size=1e9&overlap=-1&autorun=yes",
    );
    expect(params).toMatchObject({
      documentId: null,
      method: null,
      size: null,
      overlap: null,
      autorun: false,
    });
    expect(params.problems).toHaveLength(4);
    expect(params.problems.join(" ")).not.toContain("script");
    expect(parse("size=31").size).toBeNull();
    expect(parse("size=8193").size).toBeNull();
    expect(parse("").problems).toEqual([]);
  });

  it("writes the link that it reads", () => {
    const url = visualizerUrl({
      documentId: DOC,
      method: "recursive",
      size: 512,
      overlap: 50,
      autorun: true,
    });
    expect(url).toBe(
      `/visualizer?documentId=${DOC}&method=recursive&size=512&overlap=50&autorun=1`,
    );
  });
});
