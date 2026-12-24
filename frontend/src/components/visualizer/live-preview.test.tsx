// covers: F-UI-32
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { LivePreview, SAMPLE_TEXT } from "@/components/visualizer/live-preview";
import type { ChunkSettings } from "@/lib/chunk-config";
import { failure, json } from "@/test/fixtures/auth";
import { previewOf, visualizerServer } from "@/test/fixtures/visualizer";
import { renderWithClient } from "@/test/render";

let server = visualizerServer();

beforeEach(() => {
  server = visualizerServer();
  vi.stubGlobal(
    "fetch",
    vi.fn((request: Request) => server.fetch(request)),
  );
});

afterEach(() => vi.unstubAllGlobals());

const RECURSIVE: ChunkSettings = {
  method: "recursive",
  chunk_size: 128,
  overlap: 0,
};

const box = () => screen.findByLabelText("Text to chunk");
const spans = () => [
  ...(screen.queryByTestId("chunk-text")?.querySelectorAll("[data-chunks]") ??
    []),
];
const type = async (value: string) =>
  fireEvent.change(await box(), { target: { value } });
const wait = (ms: number) =>
  act(() => new Promise((resolve) => setTimeout(resolve, ms)));
const chunked = () => waitFor(() => expect(spans().length).toBeGreaterThan(0));

describe("the live preview", () => {
  it("chunks the sample text by itself, once, and reports it", async () => {
    renderWithClient(
      <StrictMode>
        <LivePreview config={RECURSIVE} />
      </StrictMode>,
    );
    await chunked();
    expect(SAMPLE_TEXT.split("\n\n")).toHaveLength(3);
    expect(server.previews).toEqual([{ text: SAMPLE_TEXT, config: RECURSIVE }]);
    expect(
      screen.getByText(
        /chunks, average 128 characters, in .* including the network/,
      ),
    ).toBeVisible();
    expect(screen.getByTestId("chunk-text").textContent).toBe(SAMPLE_TEXT);
  });

  it("waits for typing to stop and clears old chunks meanwhile", async () => {
    renderWithClient(<LivePreview config={RECURSIVE} />);
    await chunked();
    await type("first");
    expect(spans()).toHaveLength(0);
    await wait(200);
    await type("second");
    await wait(300);
    expect(server.previews).toHaveLength(1);
    await chunked();
    expect(server.previews.map((p) => p.text)).toEqual([SAMPLE_TEXT, "second"]);
    fireEvent.click(screen.getByRole("button", { name: "Reset" }));
    expect(await box()).toHaveValue(SAMPLE_TEXT);
  });

  it("shows the message of a failure and no old chunks", async () => {
    renderWithClient(<LivePreview config={RECURSIVE} />);
    await chunked();
    server.preview = () => failure(400, "BAD_REQUEST", "That did not work");
    await type("again");
    expect(await screen.findByText("That did not work")).toBeVisible();
    expect(spans()).toHaveLength(0);
  });

  it("runs a method that can call a model only when asked", async () => {
    const config = { method: "contextual", base_method: "recursive" };
    renderWithClient(
      <LivePreview config={{ ...config, chunk_size: 128, overlap: 0 }} />,
    );
    await box();
    await type("something else");
    await wait(700);
    expect(server.previews).toHaveLength(0);
    server.preview = (body) =>
      json({
        ...previewOf(body.text!, 128),
        context: { provider: "fake" },
      });
    fireEvent.click(screen.getByRole("button", { name: "Run preview" }));
    await chunked();
    expect(server.previews).toHaveLength(1);
    expect(screen.getByText("Stub LLM")).toBeVisible();
    await type("changed");
    await wait(700);
    expect(server.previews).toHaveLength(1);
    expect(spans()).toHaveLength(0);
  });

  it("asks for nothing with bad settings or too much text", async () => {
    renderWithClient(
      <LivePreview config={{ ...RECURSIVE, overlap: 100 }} onApply={vi.fn()} />,
    );
    expect(
      await screen.findByText(/use at most half the size \(64\)/),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Use these settings" }),
    ).toBeDisabled();
    await wait(700);
    expect(server.previews).toHaveLength(0);
  });

  it("counts the limit in code points", async () => {
    renderWithClient(<LivePreview config={RECURSIVE} />);
    await chunked();
    // 200,000 code points in 400,000 UTF-16 units: allowed.
    server.preview = () => json(previewOf("", 1));
    await type("😀".repeat(200_000));
    await waitFor(() => expect(server.previews).toHaveLength(2));
    await type("a".repeat(200_001));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "200,001 characters. A preview takes at most 200,000",
    );
    await wait(700);
    expect(server.previews).toHaveLength(2);
  });

  it("hands the settings to the caller", async () => {
    const apply = vi.fn();
    renderWithClient(<LivePreview config={RECURSIVE} onApply={apply} />);
    fireEvent.click(
      await screen.findByRole("button", { name: "Use these settings" }),
    );
    expect(apply).toHaveBeenCalledWith(RECURSIVE);
  });
});
