import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { POLL_MS, RECONNECT_MS, useJobEvents } from "./sse";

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
  // Hooks share streams and a stream limit: none may outlive its test.
  cleanup();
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

  it("keeps opening the stream again, ever more slowly, while the job is still running", async () => {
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
    // After 0, 2, 6 and 14 seconds.
    expect(FakeEventSource.all).toHaveLength(4);
    expect(result.current.status).toBe("running");
    expect(result.current.error).toMatch(/Live updates stopped/);
  });
});

const open = () => FakeEventSource.all.filter((source) => source.readyState !== 2);
const openJobs = () => open().map((source) => source.url.split("/").at(-2));
const askedFor = () =>
  fetchMock.mock.calls.map(([request]) => request.url.split("/").at(-1));
const row = (status: string, more: object = {}) =>
  Response.json({
    status,
    progress: status === "completed" ? 100 : 30,
    message: null,
    error: null,
    result: status === "completed" ? { chunks: 3 } : null,
    ...more,
  });
const refusal = (status: number) =>
  Response.json(
    { error: { code: "X", message: `Refused ${status}` } },
    { status },
  );
const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const hidden = (value: boolean) => {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue(
    value ? "hidden" : "visible",
  );
  document.dispatchEvent(new Event("visibilitychange"));
};

function follow(id: string, onDone = vi.fn()) {
  return { ...renderHook(() => useJobEvents(id, { onDone })), onDone };
}

describe("the stream limit", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    fetchMock.mockImplementation(async () => row("running"));
  });
  afterEach(() => vi.restoreAllMocks());

  const seven = () => [1, 2, 3, 4, 5, 6, 7].map((n) => follow(`j${n}`));

  it("opens two streams for seven jobs and polls the others", async () => {
    const hooks = seven();
    await pass(0);
    expect(openJobs()).toEqual(["j1", "j2"]);
    expect(askedFor()).toEqual(["j3", "j4", "j5", "j6", "j7"]);
    expect(hooks[6]!.result.current).toMatchObject({
      status: "running",
      progress: 30,
      connected: false,
      error: null,
    });
    await pass(POLL_MS);
    expect(askedFor()).toHaveLength(10);
    expect(FakeEventSource.all).toHaveLength(2);
  });

  it("reports a polled job once, when it finishes", async () => {
    follow("j1");
    follow("j2");
    const third = follow("j3");
    await pass(0);
    fetchMock.mockImplementation(async () => row("completed"));
    await pass(POLL_MS);
    expect(third.result.current).toMatchObject({
      status: "completed",
      result: { chunks: 3 },
    });
    await pass(10 * POLL_MS);
    expect(askedFor()).toHaveLength(2);
    expect(third.onDone).toHaveBeenCalledExactlyOnceWith({
      jobId: "j3",
      status: "completed",
      result: { chunks: 3 },
      error: null,
    });
  });

  it("gives a freed stream to the job that has waited longest", async () => {
    const hooks = seven();
    await pass(0);
    act(() => open()[0]!.emit("completed", { status: "completed" }));
    await pass(0);
    expect(openJobs()).toEqual(["j2", "j3"]);
    hooks[1]!.unmount();
    await pass(0);
    expect(openJobs()).toEqual(["j3", "j4"]);
    fetchMock.mockClear();
    await pass(POLL_MS);
    expect(askedFor()).toEqual(["j5", "j6", "j7"]);
    act(() => open()[0]!.emit("completed", { status: "completed" }));
    expect(hooks[2]!.onDone).toHaveBeenCalledTimes(1);
  });

  it("does not poll while the tab is hidden, and polls at once when it is back", async () => {
    follow("j1");
    follow("j2");
    follow("j3");
    await pass(0);
    act(() => hidden(true));
    await pass(20 * POLL_MS);
    expect(askedFor()).toHaveLength(1);
    act(() => hidden(false));
    await pass(0);
    expect(askedFor()).toHaveLength(2);
  });

  it("shares one stream between hooks on one job", async () => {
    const first = follow("j1");
    act(() => latest().emit("progress", { status: "running", progress: 40 }));
    const second = follow("j1");
    follow("j2");
    expect(FakeEventSource.all).toHaveLength(2);
    expect(second.result.current.progress).toBe(40);
    act(() =>
      FakeEventSource.all[0]!.emit("completed", { status: "completed" }),
    );
    expect(first.onDone).toHaveBeenCalledTimes(1);
    expect(second.onDone).toHaveBeenCalledTimes(1);
    const late = follow("j1");
    expect(late.result.current.status).toBe("completed");
    expect(late.onDone).toHaveBeenCalledTimes(1);
    expect(FakeEventSource.all).toHaveLength(2);
  });

  it("keeps a shared stream until its last hook leaves", () => {
    const first = follow("j1");
    const second = follow("j1");
    first.unmount();
    expect(open()).toHaveLength(1);
    second.unmount();
    expect(open()).toHaveLength(0);
  });
});

describe("without the API", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.restoreAllMocks());

  const refuse = () => act(() => latest().fail(2));

  it("follows the job again after a minute away", async () => {
    const back = Date.now() + 60_000;
    fetchMock.mockImplementation(async () => {
      if (Date.now() < back) throw new TypeError("fetch failed");
      return row("completed");
    });
    const { result, onDone } = follow("j1");
    let checked = false;
    for (let second = 0; second < 120; second += 1) {
      if (latest().readyState !== 2) await refuse();
      await pass(1000);
      if (second === 30) {
        checked = true;
        expect(result.current.status).toBe("queued");
        expect(result.current.error).toMatch(/Could not reach the server/);
      }
    }
    expect(checked).toBe(true);
    expect(result.current).toMatchObject({ status: "completed", error: null });
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("waits 2, 4, 8, 16 and then 30 seconds", async () => {
    fetchMock.mockImplementation(async () => refusal(503));
    follow("j1");
    for (const [index, wait] of [2, 4, 8, 16, 30, 30].entries()) {
      await refuse();
      await pass(wait * 1000 - 1);
      expect(FakeEventSource.all).toHaveLength(index + 1);
      await pass(1);
      expect(FakeEventSource.all).toHaveLength(index + 2);
    }
  });

  it("clears the error once the stream is back", async () => {
    fetchMock.mockImplementation(async () => refusal(502));
    const { result } = follow("j1");
    await refuse();
    await pass(0);
    expect(result.current.error).toBe("Refused 502");
    await pass(2000);
    act(() => latest().open());
    expect(result.current).toMatchObject({ error: null, connected: true });
  });

  it.each(["online", "visible"])("tries at once on %s", async (event) => {
    fetchMock.mockImplementation(async () => refusal(503));
    follow("j1");
    for (let attempt = 0; attempt < 5; attempt += 1) {
      await refuse();
      await pass(30_000);
    }
    await refuse();
    await pass(0);
    const before = FakeEventSource.all.length;
    act(() => {
      if (event === "online") window.dispatchEvent(new Event("online"));
      else hidden(false);
    });
    expect(FakeEventSource.all).toHaveLength(before + 1);
    // The timer it replaces does not open another.
    await pass(60_000);
    expect(FakeEventSource.all).toHaveLength(before + 1);
  });

  it.each([401, 403, 404])("stops for good on %i", async (status) => {
    window.history.replaceState(null, "", "/login");
    fetchMock.mockImplementation(async () => refusal(status));
    const { result } = follow("j1");
    await refuse();
    await pass(120_000);
    act(() => void window.dispatchEvent(new Event("online")));
    await pass(0);
    expect(result.current.error).toBe(`Refused ${status}`);
    expect(FakeEventSource.all).toHaveLength(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    window.history.replaceState(null, "", "/");
  });
});
