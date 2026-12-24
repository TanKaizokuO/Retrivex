import { act, renderHook, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { RECONNECT_MS, useJobEvents } from "./sse";

class FakeEventSource {
  static all: FakeEventSource[] = [];
  readyState = 0;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  private listeners = new Map<string, (event: Event) => void>();

  constructor(readonly url: string) {
    FakeEventSource.all.push(this);
  }
  addEventListener(name: string, listener: (event: Event) => void) {
    this.listeners.set(name, listener);
  }
  close() {
    this.readyState = 2;
  }
  open() {
    this.readyState = 1;
    this.onopen?.();
  }
  emit(name: string, data: unknown) {
    if (this.readyState === 2) return;
    const text = typeof data === "string" ? data : JSON.stringify(data);
    this.listeners.get(name)?.(new MessageEvent(name, { data: text }));
  }
  fail(readyState: 0 | 2) {
    this.readyState = readyState;
    this.onerror?.();
  }
}

const latest = () => FakeEventSource.all.at(-1)!;
const fetchMock = vi.fn<(request: Request) => Promise<Response>>();

beforeEach(() => {
  FakeEventSource.all = [];
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("useJobEvents", () => {
  it("is idle without a job", () => {
    const { result } = renderHook(() => useJobEvents(null));
    expect(result.current.status).toBe("idle");
    expect(FakeEventSource.all).toHaveLength(0);
  });

  it("follows progress, then closes on the final event", () => {
    const onDone = vi.fn();
    const { result } = renderHook(() => useJobEvents("j1", { onDone }));
    expect(result.current.status).toBe("queued");
    expect(latest().url).toBe("/api/v1/jobs/j1/events");

    act(() => {
      latest().open();
      latest().emit("progress", {
        status: "running",
        progress: 40,
        message: "Embedding",
      });
    });
    expect(result.current).toMatchObject({
      status: "running",
      progress: 40,
      message: "Embedding",
      connected: true,
    });

    act(() => {
      latest().emit("completed", {
        status: "completed",
        progress: 100,
        message: null,
        result: { chunks: 3 },
      });
    });
    expect(result.current).toMatchObject({
      status: "completed",
      progress: 100,
      result: { chunks: 3 },
      connected: false,
    });
    expect(latest().readyState).toBe(2);
    expect(onDone).toHaveBeenCalledExactlyOnceWith({
      jobId: "j1",
      status: "completed",
      result: { chunks: 3 },
      error: null,
    });
  });

  it.each(["failed", "cancelled"])("closes on %s", (status) => {
    const { result } = renderHook(() => useJobEvents("j1"));
    act(() => latest().emit(status, { status, error: "broke" }));
    expect(result.current.status).toBe(status);
    expect(result.current.error).toBe("broke");
    expect(latest().readyState).toBe(2);
  });

  it("reports a job once when the effect runs twice", () => {
    const onDone = vi.fn();
    const { rerender } = renderHook(
      ({ id }: { id: string | null }) => useJobEvents(id, { onDone }),
      { initialProps: { id: "j1" as string | null }, wrapper: StrictMode },
    );
    expect(FakeEventSource.all).toHaveLength(2);
    expect(FakeEventSource.all[0]!.readyState).toBe(2);
    act(() => latest().emit("completed", { status: "completed" }));
    // Coming back to the same job replays its final event.
    rerender({ id: null });
    rerender({ id: "j1" });
    act(() => latest().emit("completed", { status: "completed" }));
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("starts afresh for another job and closes the old stream", () => {
    const { result, rerender, unmount } = renderHook(
      ({ id }) => useJobEvents(id),
      { initialProps: { id: "j1" } },
    );
    const first = latest();
    act(() => first.emit("progress", { status: "running", progress: 70 }));
    rerender({ id: "j2" });
    expect(first.readyState).toBe(2);
    expect(result.current).toMatchObject({ status: "queued", progress: 0 });
    unmount();
    expect(latest().readyState).toBe(2);
  });

  it("leaves a dropped connection to EventSource and ignores bad data", () => {
    const { result } = renderHook(() => useJobEvents("j1"));
    act(() => {
      latest().open();
      latest().emit("progress", "not json");
      latest().fail(0);
    });
    expect(result.current).toMatchObject({ connected: false, error: null });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("asks for the job when the stream is refused", async () => {
    fetchMock.mockResolvedValue(
      Response.json(
        { error: { code: "NOT_FOUND", message: "Job not found" } },
        { status: 404 },
      ),
    );
    const { result } = renderHook(() => useJobEvents("j1"));
    act(() => latest().fail(2));
    await waitFor(() => expect(result.current.error).toBe("Job not found"));
    expect(new URL(fetchMock.mock.calls[0]![0].url).pathname).toBe(
      "/api/v1/jobs/j1",
    );
    expect(FakeEventSource.all).toHaveLength(1);
  });

  it("takes a finished job from that answer", async () => {
    const onDone = vi.fn();
    fetchMock.mockResolvedValue(
      Response.json({
        status: "failed",
        progress: 20,
        message: null,
        error: "No text",
        result: null,
      }),
    );
    const { result } = renderHook(() => useJobEvents("j1", { onDone }));
    act(() => latest().fail(2));
    await waitFor(() => expect(result.current.status).toBe("failed"));
    expect(result.current.error).toBe("No text");
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("opens the stream again while the job is still running, a limited number of times", async () => {
    vi.useFakeTimers();
    fetchMock.mockImplementation(async () =>
      Response.json({
        status: "running",
        progress: 10,
        message: null,
        error: null,
        result: null,
      }),
    );
    const { result } = renderHook(() => useJobEvents("j1"));
    for (let attempt = 0; attempt < 8; attempt += 1) {
      await act(async () => {
        latest().fail(2);
        await vi.advanceTimersByTimeAsync(RECONNECT_MS);
      });
    }
    expect(FakeEventSource.all).toHaveLength(6);
    expect(result.current.status).toBe("running");
    expect(result.current.error).toMatch(/Live updates stopped/);
  });
});
