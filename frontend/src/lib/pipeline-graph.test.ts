// covers: F-UI-19
import { describe, expect, expectTypeOf, it } from "vitest";

import type { components } from "@/lib/api/schema";
import type { PipelineChoices } from "@/lib/api/types";
import {
  buildLinearGraph,
  graphFromChoices,
  type LinearGraphInput,
  type NodeConfigs,
  type NodeType,
  type PipelineGraph,
  type PipelineOrigin,
} from "@/lib/pipeline-graph";
// The same file is checked against `build.py` and the API by the backend's tests.
import fixtures from "@/lib/pipeline-graph.fixtures.json";

type Schemas = components["schemas"];

const types = (graph: PipelineGraph) => graph.nodes.map((node) => node.type);

describe("buildLinearGraph", () => {
  it("has 7 nodes in order, joined in a line", () => {
    const graph = buildLinearGraph();
    expect(types(graph)).toEqual([
      "source",
      "chunker",
      "embedder",
      "vector_store",
      "retriever",
      "reranker",
      "generator",
    ]);
    expect(graph).toEqual(fixtures.defaults.graph);
  });

  it("leaves the reranker out for null, and closes the gap", () => {
    const graph = buildLinearGraph({ reranker: null });
    expect(graph.nodes).toHaveLength(6);
    expect(types(graph)).not.toContain("reranker");
    expect(graph.edges).toContainEqual({
      source: "retriever-1",
      target: "generator-1",
    });
    expect(graph.nodes.at(-1)?.position).toEqual({ x: 1300, y: 0 });
  });

  it("shares no object between two calls, or with its input", () => {
    const input: LinearGraphInput = {
      reranker: { parameters: { a: 1 } },
      settings: { origin: { kind: "preset", ref: "x" } },
    };
    const first = buildLinearGraph(input);
    const second = buildLinearGraph(input);
    const objects = (value: unknown): object[] =>
      value && typeof value === "object"
        ? [value, ...Object.values(value).flatMap(objects)]
        : [];
    const seen = new Set([...objects(first), ...objects(input)]);
    expect(objects(second).filter((object) => seen.has(object))).toEqual([]);
  });
});

describe("graphFromChoices", () => {
  it.each(["choices_without_reranker", "choices_with_reranker"] as const)(
    "puts each pick on its config key: %s",
    (name) => {
      const { choices, origin, input, graph } = fixtures[name];
      const built = graphFromChoices(
        choices as PipelineChoices,
        origin as PipelineOrigin,
      );
      expect(built).toEqual(graph);
      expect(buildLinearGraph(input as LinearGraphInput)).toEqual(graph);
    },
  );
});

it("matches the contract's types", () => {
  type ContractNode = Schemas["PipelineCreate"]["nodes"][number];
  expectTypeOf<NodeType>().toEqualTypeOf<ContractNode["type"]>();
  expectTypeOf<{
    [T in NodeType]: NonNullable<Extract<ContractNode, { type: T }>["config"]>;
  }>().toEqualTypeOf<{ [T in NodeType]: NodeConfigs[T] }>();
  expectTypeOf<PipelineGraph["settings"]>().toEqualTypeOf<
    Partial<NonNullable<Schemas["PipelineCreate"]["settings"]>>
  >();
});
