/**
 * Which nodes may be added and connected, by the table of `GET /pipelines/rules`. The same rules
 * as the server; a fixture test ties the two. Pure.
 */
import type { PipelineRules } from "@/lib/api/types";

export interface RuleNode {
  id: string;
  type: string;
}

export interface RuleEdge {
  source: string;
  target: string;
}

function rule(rules: PipelineRules, type: string) {
  return rules.node_types.find((entry) => entry.type === type);
}

export function typeLabel(rules: PipelineRules, type: string): string {
  return rule(rules, type)?.label ?? type;
}

/** Whether a node of type `from` may feed a node of type `to`. */
export function isAllowed(
  rules: PipelineRules,
  from: string,
  to: string,
): boolean {
  return rules.edges.some((e) => e.source === from && e.target === to);
}

function reaches(
  edges: readonly RuleEdge[],
  from: string,
  to: string,
): boolean {
  const seen = new Set<string>();
  const next = [from];
  while (next.length > 0) {
    const id = next.pop() as string;
    if (id === to) return true;
    if (seen.has(id)) continue;
    seen.add(id);
    for (const edge of edges) {
      if (edge.source === id) next.push(edge.target);
    }
  }
  return false;
}

/** Why `candidate` may not join `edges`, naming both types, or null when it may. */
export function connectionProblem(
  rules: PipelineRules,
  nodes: readonly RuleNode[],
  edges: readonly RuleEdge[],
  candidate: RuleEdge,
): string | null {
  const source = nodes.find((n) => n.id === candidate.source);
  const target = nodes.find((n) => n.id === candidate.target);
  if (!source || !target) return "That node is no longer on the canvas.";
  const from = typeLabel(rules, source.type);
  const to = typeLabel(rules, target.type);
  if (!isAllowed(rules, source.type, target.type)) {
    const targets = rules.edges
      .filter((e) => e.source === source.type)
      .map((e) => typeLabel(rules, e.target));
    const hint = targets.length
      ? `${from} connects to ${targets.join(" or ")}.`
      : `${from} connects to nothing.`;
    return `${from} cannot connect to ${to}. ${hint}`;
  }
  if (source.id === target.id) return `${from} cannot connect to itself.`;
  if (
    edges.some(
      (e) => e.source === candidate.source && e.target === candidate.target,
    )
  ) {
    return `This ${from} is already connected to this ${to}.`;
  }
  const inputs = edges.filter((e) => e.target === target.id).length;
  const max = rule(rules, target.type)?.max_inputs ?? 0;
  if (inputs >= max) {
    return `${from} cannot connect to ${to}: ${to} takes ${max === 1 ? "one input and already has it" : `${max} inputs and already has them`}. Remove that connection first.`;
  }
  if (reaches(edges, candidate.target, candidate.source)) {
    return `${from} cannot connect to ${to}: it would make a loop.`;
  }
  if (edges.length >= rules.limits.max_edges) {
    return `${from} cannot connect to ${to}: a pipeline has at most ${rules.limits.max_edges} connections.`;
  }
  return null;
}

/** Why one more node of `type` may not be added, or null when it may. */
export function addProblem(
  rules: PipelineRules,
  nodes: readonly { type?: string }[],
  type: string,
): string | null {
  if (nodes.length >= rules.limits.max_nodes) {
    return `A pipeline has at most ${rules.limits.max_nodes} nodes.`;
  }
  const max = rule(rules, type)?.max;
  if (typeof max === "number") {
    const count = nodes.filter((n) => n.type === type).length;
    if (count >= max) {
      return `A pipeline has at most ${max} ${typeLabel(rules, type)} ${max === 1 ? "node" : "nodes"}.`;
    }
  }
  return null;
}

/**
 * The ids of the edges of a stored graph that the rules refuse: a pair that is not allowed, a
 * second input, a repeat or a loop. They are drawn as errors and kept.
 */
export function refusedEdges(
  rules: PipelineRules,
  nodes: readonly RuleNode[],
  edges: readonly (RuleEdge & { id: string })[],
): Set<string> {
  // The count limit is about adding: an edge already there is not refused for it.
  const open = {
    ...rules,
    limits: { ...rules.limits, max_edges: Number.POSITIVE_INFINITY },
  };
  const types = new Map(nodes.map((n) => [n.id, n.type]));
  // Edges between types that never connect must not make a legal edge look like one too many.
  const possible = edges.filter(
    (e) =>
      e.source !== e.target &&
      isAllowed(rules, types.get(e.source) ?? "", types.get(e.target) ?? ""),
  );
  return new Set(
    edges
      .filter(
        (edge) =>
          connectionProblem(
            open,
            nodes,
            possible.filter((other) => other !== edge),
            edge,
          ) !== null,
      )
      .map((edge) => edge.id),
  );
}
