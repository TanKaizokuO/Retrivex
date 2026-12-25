// covers: F-UI-04, F-EVL-02, F-ING-01
/** Review F3b, refusals: the wait is named, and Retry is offered only where it can help. */
import { fireEvent, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { SynthesizeDialog } from "@/components/datasets/synthesize-dialog";
import { ErrorState } from "@/components/states";
import { UploadStatus } from "@/components/upload/upload-status";
import { ApiError } from "@/lib/api/errors";
import { renderWithClient } from "@/test/render";

afterEach(() => vi.unstubAllGlobals());

const refusal = (
  status: number,
  reason: string,
  message: string,
  retryAfter: number | null = null,
) =>
  new ApiError({
    status,
    code: "BAD_REQUEST",
    message,
    details: { reason },
    retryAfter,
  });

const FULL = refusal(413, "quota_exceeded", "Your limit of 5 is reached");
const UPLOADS = refusal(429, "too_many_uploads", "Too many uploads at once", 5);

const upload = (error: ApiError) =>
  renderWithClient(
    <UploadStatus
      state={{ phase: "error", error, failed: [], skipped: [] }}
      onCancel={() => {}}
      onRetry={() => {}}
      onDismiss={() => {}}
    />,
  );

describe("a refused upload", () => {
  it("names the wait and offers Retry when trying again can help", () => {
    upload(UPLOADS);
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Try again in 5 seconds.",
    );
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("offers no Retry at a limit", () => {
    upload(FULL);
    expect(screen.getByRole("alert")).toHaveTextContent(FULL.message);
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });
});

describe("the error block", () => {
  it.each([
    [FULL, false],
    [refusal(422, "analysis_limit", "The text is too long to analyse"), false],
    [refusal(422, "extraction_limit", "More than 1 MB of text"), false],
    [refusal(422, "no_text", "No text could be extracted"), false],
    [refusal(408, "request_timeout", "The request body took too long"), true],
    [refusal(429, "busy", "The server is busy", 10), true],
  ])("offers Retry only where it can help: %s", (error, helps) => {
    renderWithClient(<ErrorState error={error} onRetry={() => {}} />);
    expect(screen.queryByRole("button", { name: "Retry" }) !== null).toBe(helps);
    if (error.retryAfter !== null) {
      expect(screen.getByRole("alert")).toHaveTextContent(
        `Try again in ${error.retryAfter} seconds.`,
      );
    }
  });
});

describe("a refused synthesis", () => {
  it("names the wait in the dialog", async () => {
    vi.stubGlobal(
      "fetch",
      async () =>
        new Response(
          JSON.stringify({
            error: {
              code: "RATE_LIMIT_EXCEEDED",
              message: "Your other requests are still being saved",
              details: { reason: "busy" },
            },
          }),
          {
            status: 429,
            headers: {
              "Content-Type": "application/json",
              "Retry-After": "5",
            },
          },
        ),
    );
    renderWithClient(
      <SynthesizeDialog
        open
        onOpenChange={() => {}}
        projects={[{ id: "p1", name: "One" } as never]}
        initialProject="p1"
        onStarted={() => {}}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Generate" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Try again in 5 seconds.",
    );
  });
});
