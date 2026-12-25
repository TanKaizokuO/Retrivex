// covers: F-UI-34
import { describe, expect, it } from "vitest";

import { ENDED_EARLY, mapNodeStates, type Run } from "@/lib/run-state";

const node = (status: string, extra: object = {}) =>
  ({ type: "chunker", status, ms: null, ...extra }) as never;

const run = (status: Run["status"], states: Run["node_states"]) => ({
  status,
  node_states: states,
});

describe("mapNodeStates", () => {
  it("maps every state of a run under way", () => {
    const states = mapNodeStates(
      run("running", {
        a: node("completed", { ms: 12 }),
        b: node("running"),
        c: node("pending"),
        d: node("failed", { error: { code: "x", message: "broke" } }),
        e: node("skipped", { blocked_by: "d" }),
      }),
      ["a", "b", "c", "d", "e", "new"],
      new Map([["d", "Retriever"]]),
    );
    expect(states).toEqual({
      a: { status: "completed", ms: 12 },
      b: { status: "running" },
      c: { status: "pending" },
      d: { status: "error", message: "broke" },
      e: { status: "not_run", message: "blocked by Retriever" },
      new: { status: "not_run", message: undefined },
    });
  });

  it.each(["completed", "failed", "cancelled"] as const)(
    "shows nothing as under way or done that was not, after a %s run",
    (status) => {
      expect(
        mapNodeStates(
          run(status, {
            a: node("running"),
            b: node("pending"),
            c: node("skipped"),
          }),
          ["a", "b", "c", "d"],
        ),
      ).toEqual({
        a: { status: "error", message: ENDED_EARLY },
        b: { status: "not_run" },
        c: { status: "not_run", message: undefined },
        d: { status: "not_run", message: undefined },
      });
    },
  );
});
