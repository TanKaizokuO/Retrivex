/**
 * Where chunks lie in a text. Offsets are Python code points, as the API counts them; a JavaScript
 * string counts UTF-16 units, so one emoji would shift every later chunk. Every slice, length and
 * limit goes through `CodePointText`. Pure.
 */

export class CodePointText {
  /** In code points. */
  readonly length: number;
  /** `units[i]` is where code point `i` starts in `text`; `units[length]` is `text.length`. */
  private readonly units: Uint32Array;

  constructor(readonly text: string) {
    const units = new Uint32Array(text.length + 1);
    let count = 0;
    let at = 0;
    // A string is iterated by code points, as `Array.from` does.
    for (const point of text) {
      units[count++] = at;
      at += point.length;
    }
    units[count] = at;
    this.units = units;
    this.length = count;
  }

  /** The code points from `start` up to, not including, `end`. */
  slice(start: number, end: number): string {
    const from = Math.min(Math.max(start, 0), this.length);
    const to = Math.min(Math.max(end, from), this.length);
    return this.text.slice(this.units[from], this.units[to]);
  }
}

export interface Span {
  start: number;
  end: number;
}

/** A stretch of text that the same chunks cover; none for a gap between chunks. */
export interface Segment extends Span {
  chunkIndexes: number[];
}

/**
 * Cuts `[0, length)` at every chunk start and end. The segments follow each other without a gap or
 * an overlap, so joined they are the text, and what two chunks share appears once.
 */
export function layoutSegments(
  length: number,
  chunks: readonly Span[],
): Segment[] {
  if (length <= 0) return [];
  const clamp = (value: number) => Math.min(Math.max(value, 0), length);
  const cuts = new Set([0, length]);
  for (const chunk of chunks) {
    cuts.add(clamp(chunk.start));
    cuts.add(clamp(chunk.end));
  }
  const bounds = [...cuts].sort((a, b) => a - b);
  const byStart = chunks
    .map((_, index) => index)
    .sort((a, b) => chunks[a].start - chunks[b].start || a - b);
  const segments: Segment[] = [];
  let active: number[] = [];
  let next = 0;
  for (let i = 0; i + 1 < bounds.length; i++) {
    const start = bounds[i];
    while (next < byStart.length && chunks[byStart[next]].start <= start) {
      active.push(byStart[next++]);
    }
    active = active.filter((index) => chunks[index].end > start);
    segments.push({
      start,
      end: bounds[i + 1],
      chunkIndexes: [...active].sort((a, b) => a - b),
    });
  }
  return segments;
}

/** Every chunk that covers the code point at `offset`; `end` is not part of a chunk. */
export function chunksAt(chunks: readonly Span[], offset: number): number[] {
  return chunks.flatMap((chunk, index) =>
    chunk.start <= offset && offset < chunk.end ? [index] : [],
  );
}

/** Which of the six chart colours a chunk has. They repeat. */
export function colourIndex(index: number): number {
  return index % 6;
}

/** "In chunk 3", "In chunks 3 and 4". Chunks are numbered from 1. */
export function placeLabel(indexes: readonly number[]): string {
  const numbers = indexes.map((index) => index + 1);
  if (numbers.length === 0) return "In no chunk";
  if (numbers.length === 1) return `In chunk ${numbers[0]}`;
  const last = numbers.pop();
  return `In chunks ${numbers.join(", ")} and ${last}`;
}

/** The segments that lie in `[from, to)`, cut to it. */
export function clipSegments(
  segments: readonly Segment[],
  from: number,
  to: number,
): Segment[] {
  // The first segment that ends after `from`.
  let low = 0;
  let high = segments.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    if (segments[middle].end <= from) low = middle + 1;
    else high = middle;
  }
  const clipped: Segment[] = [];
  for (let i = low; i < segments.length && segments[i].start < to; i++) {
    const { start, end, chunkIndexes } = segments[i];
    clipped.push({
      start: Math.max(start, from),
      end: Math.min(end, to),
      chunkIndexes,
    });
  }
  return clipped;
}
