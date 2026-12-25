"use client";

import {
  memo,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
  type MouseEvent,
} from "react";

import { Button } from "@/components/ui/button";
import {
  clipSegments,
  colourIndex,
  layoutSegments,
  placeLabel,
  type CodePointText,
  type Segment,
  type Span,
} from "@/lib/chunk-layout";
import { cn } from "@/lib/utils";

/** Past either of these, only a window of the text is in the page. */
const MAX_SEGMENTS = 3000;
export const MAX_UNWINDOWED = 200_000;
export const WINDOW = 50_000;

const colour = (chunk: number) => `var(--chart-${colourIndex(chunk) + 1})`;
const tint = (chunk: number, share: number) =>
  `color-mix(in srgb, ${colour(chunk)} ${share}%, transparent)`;

/** One chunk is tinted and underlined, shared text is striped, the selected chunk is stronger. */
function look(
  chunkIndexes: readonly number[],
  selected: number | null,
): CSSProperties | undefined {
  if (chunkIndexes.length === 0) return undefined;
  const chosen = selected !== null && chunkIndexes.includes(selected);
  const share = (chunk: number) =>
    chosen ? (chunk === selected ? 55 : 15) : 24;
  const style: CSSProperties = {
    boxShadow: chosen
      ? "inset 0 2px 0 var(--fg), inset 0 -2px 0 var(--fg)"
      : `inset 0 -2px 0 ${colour(chunkIndexes[0])}`,
  };
  if (chunkIndexes.length === 1) {
    style.backgroundColor = tint(chunkIndexes[0], share(chunkIndexes[0]));
  } else {
    const stripes = chunkIndexes.map(
      (chunk, i) => `${tint(chunk, share(chunk))} ${i * 5}px ${(i + 1) * 5}px`,
    );
    style.backgroundImage = `repeating-linear-gradient(135deg, ${stripes.join(", ")})`;
  }
  return style;
}

interface PieceProps {
  index: number;
  text: string;
  segment: Segment;
  /** The selected chunk, when this segment is part of it. */
  selected: number | null;
  tabbable: boolean;
}

/** One segment. Memoised, so that selecting a chunk redraws only the spans it touches. */
const Piece = memo(function Piece({
  index,
  text,
  segment,
  selected,
  tabbable,
}: PieceProps) {
  const covered = segment.chunkIndexes.length > 0;
  return (
    <span
      data-segment={index}
      data-chunks={
        covered ? segment.chunkIndexes.map((i) => i + 1).join(" ") : undefined
      }
      data-selected={selected !== null || undefined}
      title={covered ? placeLabel(segment.chunkIndexes) : undefined}
      tabIndex={covered ? (tabbable ? 0 : -1) : undefined}
      role={tabbable ? "button" : undefined}
      className={covered ? "cursor-pointer" : undefined}
      style={look(segment.chunkIndexes, selected)}
    >
      {text}
    </span>
  );
});

export interface TextChunkViewProps {
  text: CodePointText;
  /** Keep the same array while the chunks are the same. */
  chunks: readonly Span[];
  selected: number | null;
  onSelect: (index: number) => void;
  /** Names the text for a screen reader. */
  label: string;
}

/**
 * The text once, with its chunks coloured. The text is one tab stop: arrows move from one
 * segment to the next, Enter lists the chunks there. Text is rendered as text only.
 */
export function TextChunkView({
  text,
  chunks,
  selected,
  onSelect,
  label,
}: TextChunkViewProps) {
  const segments = useMemo(
    () => layoutSegments(text.length, chunks),
    [text, chunks],
  );
  const windowed =
    segments.length > MAX_SEGMENTS || text.length > MAX_UNWINDOWED;
  const pages = windowed ? Math.ceil(text.length / WINDOW) : 1;

  const [page, setPage] = useState(0);
  // The segment the keyboard is on, and the one whose chunks are listed: indexes into `visible`.
  const [active, setActive] = useState<number | null>(null);
  const [here, setHere] = useState<number | null>(null);
  const [seen, setSeen] = useState({ segments, selected });
  const box = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const focusList = useRef(false);

  if (seen.segments !== segments || seen.selected !== selected) {
    setSeen({ segments, selected });
    const chunk = selected === null ? undefined : chunks[selected];
    const from = page * WINDOW;
    let next = Math.min(page, pages - 1);
    // A chunk selected elsewhere is brought into the window.
    if (
      windowed &&
      chunk &&
      !(chunk.start < from + WINDOW && chunk.end > from)
    ) {
      next = Math.floor(chunk.start / WINDOW);
    }
    if (next !== page || seen.segments !== segments) {
      setPage(next);
      setActive(null);
      setHere(null);
    }
  }

  const visible = useMemo(
    () =>
      windowed
        ? clipSegments(segments, page * WINDOW, (page + 1) * WINDOW)
        : segments,
    [segments, windowed, page],
  );
  const texts = useMemo(
    () => visible.map((segment) => text.slice(segment.start, segment.end)),
    [text, visible],
  );
  const firstCovered = visible.findIndex((s) => s.chunkIndexes.length > 0);
  const tabStop = active !== null && visible[active] ? active : firstCovered;

  const spanOf = (index: number) =>
    box.current?.querySelector<HTMLElement>(`[data-segment="${index}"]`);

  // Show the selected chunk; nothing moves when it is already in view.
  useEffect(() => {
    if (selected === null) return;
    box.current
      ?.querySelector("[data-selected]")
      ?.scrollIntoView?.({ block: "nearest" });
  }, [selected, page]);

  useEffect(() => {
    if (!focusList.current) return;
    focusList.current = false;
    list.current?.querySelector("button")?.focus();
  });

  const activate = (index: number, byKeyboard: boolean) => {
    const { chunkIndexes } = visible[index];
    if (chunkIndexes.length === 0) return;
    setActive(index);
    // One chunk is selected at once; where several share the place, they are listed.
    if (chunkIndexes.length === 1) {
      setHere(null);
      onSelect(chunkIndexes[0]);
    } else {
      setHere(index);
      focusList.current = byKeyboard;
    }
  };

  const segmentOf = (event: { target: EventTarget }) => {
    const span = (event.target as HTMLElement).closest<HTMLElement>(
      "[data-segment]",
    );
    return span ? Number(span.dataset.segment) : null;
  };

  const click = (event: MouseEvent) => {
    // A drag that selects text is not a click on a chunk.
    if (window.getSelection()?.toString()) return;
    const index = segmentOf(event);
    if (index !== null) activate(index, false);
  };

  const key = (event: KeyboardEvent) => {
    const index = segmentOf(event);
    if (index === null) return;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      activate(index, true);
      return;
    }
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[
      event.key
    ];
    let next: number | null = null;
    const covered = (i: number) => visible[i].chunkIndexes.length > 0;
    if (step) {
      for (let i = index + step; i >= 0 && i < visible.length; i += step) {
        if (covered(i)) {
          next = i;
          break;
        }
      }
    } else if (event.key === "Home") {
      next = firstCovered;
    } else if (event.key === "End") {
      next = visible.length - 1;
      while (next > 0 && !covered(next)) next -= 1;
    } else {
      return;
    }
    event.preventDefault();
    if (next !== null && next >= 0) {
      setActive(next);
      spanOf(next)?.focus();
    }
  };

  const turn = (next: number) => {
    setPage(next);
    setActive(null);
    setHere(null);
    if (box.current) box.current.scrollTop = 0;
  };

  const listed = here === null ? undefined : visible[here];

  return (
    <div className="flex min-w-0 flex-col gap-2">
      {listed ? (
        <div
          ref={list}
          role="group"
          aria-label="Chunks at this place"
          className="flex flex-wrap items-center gap-2 text-13"
          onKeyDown={(event) => {
            if (event.key !== "Escape") return;
            spanOf(here!)?.focus();
            setHere(null);
          }}
        >
          <span className="text-muted">{placeLabel(listed.chunkIndexes)}:</span>
          {listed.chunkIndexes.map((chunk) => (
            <Button
              key={chunk}
              size="sm"
              aria-pressed={chunk === selected}
              className={cn(chunk === selected && "outline-2 outline-accent")}
              onClick={() => onSelect(chunk)}
            >
              <span
                aria-hidden
                className="size-3 rounded-sm"
                style={{ backgroundColor: colour(chunk) }}
              />
              Chunk {chunk + 1}
            </Button>
          ))}
        </div>
      ) : null}
      {pages > 1 ? (
        <div className="flex flex-wrap items-center gap-2 text-13">
          <Button
            size="sm"
            disabled={page === 0}
            onClick={() => turn(page - 1)}
          >
            Previous part
          </Button>
          <Button
            size="sm"
            disabled={page >= pages - 1}
            onClick={() => turn(page + 1)}
          >
            Next part
          </Button>
          <span role="status" className="text-muted">
            Characters {(page * WINDOW + 1).toLocaleString("en-US")} to{" "}
            {Math.min((page + 1) * WINDOW, text.length).toLocaleString("en-US")}{" "}
            of {text.length.toLocaleString("en-US")}
          </span>
        </div>
      ) : null}
      {/* The box scrolls, so it can be reached by keyboard even without chunks. */}
      <div
        ref={box}
        role="group"
        aria-label={label}
        tabIndex={firstCovered < 0 ? 0 : undefined}
        data-testid="chunk-text"
        onClick={click}
        onKeyDown={key}
        className="max-h-[70vh] min-h-32 overflow-auto rounded-md border border-border bg-surface p-3 leading-7 wrap-anywhere whitespace-pre-wrap"
      >
        {visible.map((segment, index) => (
          <Piece
            key={segment.start}
            index={index}
            text={texts[index]}
            segment={segment}
            selected={
              selected !== null && segment.chunkIndexes.includes(selected)
                ? selected
                : null
            }
            tabbable={index === tabStop}
          />
        ))}
      </div>
    </div>
  );
}
