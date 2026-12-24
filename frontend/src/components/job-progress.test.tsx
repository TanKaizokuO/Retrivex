import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { JobProgress } from "@/components/job-progress";
import { json } from "@/test/fixtures/auth";
import { renderWithClient } from "@/test/render";

class FakeEventSource {
  static latest: FakeEventSource;
  readyState = 1;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  private listeners = new Map<string, (event: Event) => void>();
  constructor(readonly url: string) {
    FakeEventSource.latest = this;
  }
  addEventListener(name: string, listener: (event: Event) => void) {
    this.listeners.set(name, listener);
  }
  close() {
    this.readyState = 2;
  }
  emit(name: string, data: unknown) {
    this.listeners.get(name)?.(
      new MessageEvent(name, { data: JSON.stringify(data) }),
    );
  }
}

const fetchMock = vi.fn<(request: Request) => Promise<Response>>();

beforeEach(() => {
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

describe("JobProgress", () => {
  it("shows live progress, cancels, and reports the end once", async () => {
    fetchMock.mockImplementation(async () => json({}));
    const onDone = vi.fn();
    renderWithClient(
      <JobProgress jobId="job-1" label="Chunking" onDone={onDone} />,
    );
    act(() =>
      FakeEventSource.latest.emit("progress", {
        status: "running",
        progress: 40,
        message: "Chunking 2/5",
      }),
    );
    expect(screen.getByRole("progressbar", { name: "Chunking" })).toHaveAttribute(
      "aria-valuenow",
      "40",
    );
    expect(screen.getByRole("status")).toHaveTextContent("RunningChunking 2/5");

    await userEvent
      .setup()
      .click(screen.getByRole("button", { name: "Cancel job" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    const request = fetchMock.mock.calls[0][0];
    expect([request.method, new URL(request.url).pathname]).toEqual([
      "POST",
      "/api/v1/jobs/job-1/cancel",
    ]);

    act(() =>
      FakeEventSource.latest.emit("cancelled", { status: "cancelled" }),
    );
    expect(screen.queryByRole("button", { name: "Cancel job" })).toBeNull();
    expect(onDone).toHaveBeenCalledOnce();
  });
});
