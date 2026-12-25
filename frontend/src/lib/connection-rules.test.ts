// covers: F-UI-38
import { describe, expect, it } from "vitest";

import {
  addProblem,
  connectionProblem,
  isAllowed,
  refusedEdges,
} from "@/lib/connection-rules";
import rules from "@/test/fixtures/pipeline-rules.json";

const types = rules.node_types.map((t) => t.type);
const nodes = [
  ...types.map((type) => ({ id: type, type })),
  { id: "embedder2", type: "embedder" },
];

const edge = (source: string, target: string) => ({ source, target });
const why = (
  source: string,
  target: string,
  edges = [] as ReturnType<typeof edge>[],
) => connectionProblem(rules, nodes, edges, edge(source, target));

describe("connection rules", () => {
  it("accepts every pair of the server's table", () => {
    for (const { source, target } of rules.edges) {
      expect(isAllowed(rules, source, target)).toBe(true);
      expect(why(source, target)).toBeNull();
    }
  });

  it("refuses every other pair, naming both types", () => {
    const allowed = new Set(rules.edges.map((e) => `${e.source}>${e.target}`));
    for (const from of rules.node_types) {
      for (const to of rules.node_types) {
        if (allowed.has(`${from.type}>${to.type}`)) continue;
        const message = why(from.type, to.type);
        expect(message).toContain(`${from.label} cannot connect to ${to.label}`);
      }
    }
    expect(why("source", "generator")).toBe(
      "Source documents cannot connect to Generator. Source documents connects to Chunker.",
    );
  });

  it("refuses the node itself, a repeat, a second input and a loop", () => {
    expect(why("chunker", "chunker")).toContain(
      "Chunker cannot connect to Chunker",
    );
    const first = [edge("embedder", "retriever")];
    expect(why("embedder", "retriever", first)).toBe(
      "This Embedder is already connected to this Retriever.",
    );
    expect(why("embedder2", "retriever", first)).toBe(
      "Embedder cannot connect to Retriever: Retriever takes one input and already has it. Remove that connection first.",
    );
    // The table itself has no cycle; a looser one shows the check.
    const loose = {
      ...rules,
      edges: [...rules.edges, edge("retriever", "embedder")],
    };
    expect(
      connectionProblem(loose, nodes, first, edge("retriever", "embedder")),
    ).toBe("Retriever cannot connect to Embedder: it would make a loop.");
  });

  it("refuses a node past a type's maximum and past 30", () => {
    expect(addProblem(rules, [{ type: "source" }], "source")).toBe(
      "A pipeline has at most 1 Source documents node.",
    );
    expect(addProblem(rules, [{ type: "embedder" }], "embedder")).toBeNull();
    const full = Array.from({ length: 30 }, () => ({ type: "embedder" }));
    expect(addProblem(rules, full, "reranker")).toBe(
      "A pipeline has at most 30 nodes.",
    );
  });

  it("marks the stored edges the rules refuse", () => {
    const edges = [
      { id: "ok", ...edge("source", "chunker") },
      { id: "pair", ...edge("source", "generator") },
      { id: "one", ...edge("embedder", "retriever") },
      { id: "two", ...edge("vector_store", "retriever") },
      { id: "gone", ...edge("chunker", "nothing") },
    ];
    // Of two inputs into one node, each is one too many.
    expect([...refusedEdges(rules, nodes, edges)]).toEqual([
      "pair",
      "one",
      "two",
      "gone",
    ]);
    // A connection that can never be does not make a good one look like one too many.
    const beside = [
      { id: "good", ...edge("retriever", "generator") },
      { id: "bad", ...edge("source", "generator") },
    ];
    expect([...refusedEdges(rules, nodes, beside)]).toEqual(["bad"]);
  });
});
