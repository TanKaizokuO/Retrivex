"use client";

import { useState } from "react";
import { useStore } from "zustand";
import { useShallow } from "zustand/react/shallow";

import { useBuilder } from "@/components/builder/context";
import { DRAG_TYPE } from "@/components/builder/drag";
import { X_STEP } from "@/components/builder/graph-adapter";
import {
  groupColor,
  GROUPS,
  NODE_INFO,
} from "@/components/builder/node-info";
import type { NodeType } from "@/components/builder/types";
import { Input } from "@/components/ui/field";
import { addProblem } from "@/lib/connection-rules";

export function Palette() {
  const { store, rules } = useBuilder();
  const types = useStore(
    store,
    useShallow((s) => s.nodes.map((n) => n.type as string)),
  );
  const [query, setQuery] = useState("");
  const wanted = query.trim().toLowerCase();
  const matches = rules.node_types.filter((t) =>
    `${t.label} ${NODE_INFO[t.type as NodeType].description}`
      .toLowerCase()
      .includes(wanted),
  );

  /** Right of the rightmost node. */
  const add = (type: NodeType) => {
    const state = store.getState();
    const problem = addProblem(rules, state.nodes, type);
    if (problem) return state.setNotice(problem);
    const last = state.nodes.reduce<(typeof state.nodes)[number] | null>(
      (best, node) =>
        best && best.position.x >= node.position.x ? best : node,
      null,
    );
    state.addNode(
      type,
      crypto.randomUUID(),
      last
        ? { x: last.position.x + X_STEP, y: last.position.y }
        : { x: 0, y: 0 },
    );
  };

  return (
    <div className="flex flex-col gap-2">
      <h2 className="text-13 font-semibold">Nodes</h2>
      <Input
        type="search"
        aria-label="Search nodes"
        placeholder="Search"
        value={query}
        onChange={(event) => setQuery(event.target.value)}
      />
      {matches.length === 0 && (
        <p role="status" className="text-13 text-muted">
          No matching nodes
        </p>
      )}
      {GROUPS.map((group) => {
        const inGroup = matches.filter((t) => t.group === group);
        if (inGroup.length === 0) return null;
        return (
          <section key={group} aria-label={group}>
            <h3 className="mb-1 text-xs text-muted">{group}</h3>
            <ul className="grid grid-cols-2 gap-1 lg:grid-cols-1">
              {inGroup.map((entry) => {
                const type = entry.type as NodeType;
                const Icon = NODE_INFO[type].icon;
                const problem = addProblem(
                  rules,
                  types.map((t) => ({ type: t })),
                  type,
                );
                return (
                  <li key={type}>
                    <button
                      type="button"
                      className="flex h-full w-full cursor-grab items-start gap-2 rounded-sm border border-border bg-surface px-2 py-1 text-left hover:bg-sunken aria-disabled:cursor-not-allowed aria-disabled:border-dashed"
                      draggable={!problem}
                      aria-disabled={problem ? true : undefined}
                      onDragStart={(event) => {
                        event.dataTransfer.setData(DRAG_TYPE, type);
                        event.dataTransfer.effectAllowed = "copy";
                      }}
                      onClick={() => add(type)}
                    >
                      <Icon
                        aria-hidden
                        className="mt-0.5 size-4 shrink-0"
                        style={{ color: groupColor(rules, type) }}
                      />
                      <span className="min-w-0">
                        <span className="block text-13 font-medium">
                          {entry.label}
                        </span>
                        <span className="block text-xs text-muted max-lg:sr-only">
                          {NODE_INFO[type].description}
                        </span>
                        {problem && (
                          <span className="block text-xs text-warn">
                            {problem}
                          </span>
                        )}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          </section>
        );
      })}
    </div>
  );
}
