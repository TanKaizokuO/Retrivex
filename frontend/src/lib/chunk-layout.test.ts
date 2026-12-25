// covers: F-UI-27, F-UI-28
import { describe, expect, it } from "vitest";

import {
  chunksAt,
  clipSegments,
  CodePointText,
  colourIndex,
  layoutSegments,
  placeLabel,
  type Span,
} from "@/lib/chunk-layout";

const span = (start: number, end: number): Span => ({ start, end });

/** The segments cover the length with no gap and no overlap. */
function partition(length: number, chunks: Span[]) {
  const segments = layoutSegments(length, chunks);
  let at = 0;
  for (const segment of segments) {
    expect(segment.start).toBe(at);
    expect(segment.end).toBeGreaterThan(at);
    at = segment.end;
  }
  expect(at).toBe(length);
  return segments.map((s) => [s.start, s.end, s.chunkIndexes]);
}

describe("layoutSegments", () => {
  it("cuts chunks without overlap", () => {
    expect(partition(6, [span(0, 3), span(3, 6)])).toEqual([
      [0, 3, [0]],
      [3, 6, [1]],
    ]);
  });

  it("draws what two and three chunks share once", () => {
    expect(partition(10, [span(0, 6), span(3, 9), span(5, 10)])).toEqual([
      [0, 3, [0]],
      [3, 5, [0, 1]],
      [5, 6, [0, 1, 2]],
      [6, 9, [1, 2]],
      [9, 10, [2]],
    ]);
  });

  it("handles nested and identical spans", () => {
    expect(partition(8, [span(0, 8), span(2, 4), span(2, 4)])).toEqual([
      [0, 2, [0]],
      [2, 4, [0, 1, 2]],
      [4, 8, [0]],
    ]);
  });

  it("keeps gaps, also before the first and after the last chunk", () => {
    expect(partition(9, [span(2, 4), span(6, 7)])).toEqual([
      [0, 2, []],
      [2, 4, [0]],
      [4, 6, []],
      [6, 7, [1]],
      [7, 9, []],
    ]);
  });

  it("takes chunks in any order and none at all", () => {
    expect(partition(4, [span(2, 4), span(0, 2)])).toEqual([
      [0, 2, [1]],
      [2, 4, [0]],
    ]);
    expect(partition(3, [])).toEqual([[0, 3, []]]);
    expect(layoutSegments(0, [])).toEqual([]);
  });
});

describe("chunksAt", () => {
  it("returns every chunk there and treats the end as outside", () => {
    const chunks = [span(0, 5), span(3, 8)];
    expect(chunksAt(chunks, 2)).toEqual([0]);
    expect(chunksAt(chunks, 3)).toEqual([0, 1]);
    expect(chunksAt(chunks, 5)).toEqual([1]);
    expect(chunksAt(chunks, 8)).toEqual([]);
  });
});

describe("CodePointText", () => {
  // An emoji of two code points joined, a combining accent, CRLF and a flag.
  const source = "a👩‍💻b e\u0301f\r\ng 🇮🇳 end";

  it("counts and slices by code point, as the API does", () => {
    const text = new CodePointText(source);
    const points = Array.from(source);
    expect(text.length).toBe(points.length);
    expect(text.length).toBeLessThan(source.length);
    for (let start = 0; start <= points.length; start++) {
      for (let end = start; end <= points.length; end++) {
        expect(text.slice(start, end)).toBe(points.slice(start, end).join(""));
      }
    }
  });

  it("slices a chunk after an emoji to the chunk's own text", () => {
    const text = new CodePointText("😀 hello world");
    expect(text.slice(2, 7)).toBe("hello");
    expect("😀 hello world".slice(2, 7)).not.toBe("hello");
  });

  it("gives segments that join to the text exactly", () => {
    const text = new CodePointText(source);
    const chunks = [span(0, 5), span(3, 11), span(9, text.length - 1)];
    const joined = layoutSegments(text.length, chunks)
      .map((s) => text.slice(s.start, s.end))
      .join("");
    expect(joined).toBe(source);
  });

  it("stays inside the text", () => {
    const text = new CodePointText("abc");
    expect(text.slice(-4, 2)).toBe("ab");
    expect(text.slice(2, 99)).toBe("c");
    expect(text.slice(3, 1)).toBe("");
  });
});

it("clips segments to a window", () => {
  const segments = layoutSegments(100, [span(0, 40), span(30, 90)]);
  expect(clipSegments(segments, 35, 50)).toEqual([
    { start: 35, end: 40, chunkIndexes: [0, 1] },
    { start: 40, end: 50, chunkIndexes: [1] },
  ]);
  expect(clipSegments(segments, 90, 200)).toEqual([
    { start: 90, end: 100, chunkIndexes: [] },
  ]);
});

it("repeats six colours and names the chunks of a place", () => {
  expect([0, 5, 6, 13].map(colourIndex)).toEqual([0, 5, 0, 1]);
  expect(placeLabel([2])).toBe("In chunk 3");
  expect(placeLabel([2, 3])).toBe("In chunks 3 and 4");
  expect(placeLabel([0, 1, 2])).toBe("In chunks 1, 2 and 3");
});
