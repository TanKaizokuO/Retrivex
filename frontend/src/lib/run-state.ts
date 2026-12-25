/** What a run record says about each node of the canvas. Pure. */
import type { NodeRunState } from "@/components/builder/types";
import type { components } from "@/lib/api/schema";

export type Run = components["schemas"]["PipelineRunOut"];
export type RunStatus = Run["status"];

/** A run that can still change. */
export function isRunning(status: RunStatus | undefined): boolean {
  return status === "pending" || status === "running";
}

export const ENDED_EARLY = "The run ended before this node finished";

/**
 * The state of every node on the canvas. A node the run did not reach is never "completed":
 * one that was skipped or is not in the record is "not run". `names` titles the node that
 * blocked another.
 */
export function mapNodeStates(
  run: Pick<Run, "status" | "node_states">,
  nodeIds: readonly string[],
  names: ReadonlyMap<string, string> = new Map(),
): Record<string, NodeRunState> {
  const live = isRunning(run.status);
  return Object.fromEntries(
    nodeIds.map((id): [string, NodeRunState] => {
      const node = Object.hasOwn(run.node_states, id)
        ? run.node_states[id]
        : undefined;
      switch (node?.status) {
        case "completed":
          return [id, { status: "completed", ms: node.ms }];
        case "failed":
          return [id, { status: "error", message: node.error?.message }];
        case "running":
          return [
            id,
            live
              ? { status: "running" }
              : { status: "error", message: ENDED_EARLY },
          ];
        case "pending":
          return [id, { status: live ? "pending" : "not_run" }];
        default: {
          const blocker = node?.blocked_by;
          return [
            id,
            {
              status: "not_run",
              message: blocker
                ? `blocked by ${names.get(blocker) ?? blocker}`
                : undefined,
            },
          ];
        }
      }
    }),
  );
}
