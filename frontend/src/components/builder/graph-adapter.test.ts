// covers: F-UI-33
import { describe, expect, it } from "vitest";

import { toFlow, toGraph } from "@/components/builder/graph-adapter";
import type { WireGraph } from "@/components/builder/types";

describe("graph adapter", () => {
  it("gives back what came in: unknown keys, labels, edge ids and illegal edges", () => {
    const graph: WireGraph = {
      nodes: [
        {
          id: "s",
          type: "source",
          label: "My <b>documents</b>",
          position: { x: -5.5, y: 3 },
          config: { mode: "project", later: { nested: [1, 2] } },
        },
        {
          id: "g",
          type: "generator",
          label: null,
          position: { x: 0, y: 0 },
          config: {},
        },
      ],
      edges: [
        { id: "e-1", source: "s", target: "g" },
        { id: null, source: "g", target: "s" },
        { source: "s", target: "g" },
      ],
    };
    const flow = toFlow(graph);
    expect(new Set(flow.edges.map((e) => e.id)).size).toBe(3);
    expect(toGraph(flow.nodes, flow.edges)).toEqual(graph);
  });

  it("copes with a node without position or config", () => {
    const flow = toFlow({
      nodes: [
        { id: "s", type: "source" },
        { id: "c", type: "chunker" },
      ],
      edges: [],
    });
    expect(flow.nodes.map((n) => n.position)).toEqual([
      { x: 0, y: 0 },
      { x: 260, y: 0 },
    ]);
    expect(toGraph(flow.nodes, flow.edges).nodes[0]).toEqual({
      id: "s",
      type: "source",
      position: { x: 0, y: 0 },
    });
  });
});
