// covers: F-UI-33
import { screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { Project } from "@/components/project/project-view";
import { analysis } from "@/test/fixtures/analysis";
import { detail, FakeEventSource, projectServer } from "@/test/fixtures/project";
import { renderWithClient } from "@/test/render";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

beforeEach(() => {
  const server = projectServer();
  server.project = detail({ analysis_result: analysis() });
  vi.stubGlobal("fetch", vi.fn(server.fetch));
  vi.stubGlobal("EventSource", FakeEventSource);
});

afterEach(() => vi.unstubAllGlobals());

it("offers to build the recommended pipeline now that the builder exists", async () => {
  renderWithClient(<Project id="p1" />);
  expect(
    await screen.findByRole("button", { name: "Build this pipeline" }),
  ).toBeEnabled();
});
