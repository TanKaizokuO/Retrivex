// covers: F-UI-19
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { buildLinearGraph } from "@/lib/pipeline-graph";
import { pipelineName, useCreatePipeline } from "@/lib/use-create-pipeline";
import { renderWithClient } from "@/test/render";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));
vi.mock("sonner", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));

afterEach(() => {
  vi.unstubAllGlobals();
  push.mockReset();
});

function Build() {
  const { create, isPending } = useCreatePipeline();
  return (
    <button
      disabled={isPending}
      onClick={() =>
        create({
          name: pipelineName("Contracts"),
          projectId: "p1",
          graph: buildLinearGraph({ reranker: null }),
        })
      }
    >
      Build
    </button>
  );
}

it("posts the graph and opens the new pipeline", async () => {
  const bodies: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      bodies.push(await request.json());
      return Response.json({ id: "pipe-1" }, { status: 201 });
    }),
  );
  renderWithClient(<Build />);
  fireEvent.click(screen.getByRole("button", { name: "Build" }));
  await waitFor(() => expect(push).toHaveBeenCalledWith("/pipelines/pipe-1"));
  expect(bodies).toEqual([
    {
      name: "Contracts pipeline",
      project_id: "p1",
      ...buildLinearGraph({ reranker: null }),
    },
  ]);
});

it("keeps the name within the API's limit", () => {
  expect(Array.from(pipelineName("é".repeat(255)))).toHaveLength(255);
  expect(pipelineName("é".repeat(255)).endsWith(" pipeline")).toBe(true);
});
