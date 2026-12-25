"use client";

import { useRef, useState } from "react";
import { useStore } from "zustand";
import { useShallow } from "zustand/react/shallow";

import { useBuilder } from "@/components/builder/context";
import { nodeTitles, pair } from "@/components/builder/node-info";
import type { BuilderSlots } from "@/components/builder/slots";
import { Button } from "@/components/ui/button";
import { Field, Select } from "@/components/ui/field";

/** The selected node: its settings (a later part) and its connections, all usable by keyboard. */
export function SidePanel({ slots }: { slots: BuilderSlots }) {
  const { store, rules, vocabulary } = useBuilder();
  const selected = useStore(store, (s) =>
    s.nodes.find((n) => n.id === s.selectedId),
  );
  const edges = useStore(store, (s) => s.edges);
  const titles = useStore(
    store,
    useShallow((s) =>
      [...nodeTitles(s.nodes, rules)].map((entry) => entry.join("\n")),
    ),
  );
  const title = new Map(titles.map(pair));
  const [to, setTo] = useState("");
  // A button that goes away with what it did leaves the focus here, not at the top of the page.
  const panel = useRef<HTMLDivElement>(null);

  if (!selected) {
    return (
      <p className="text-13 text-muted">
        Select a node to see its connections.
      </p>
    );
  }
  const id = selected.id;
  const Config = slots.config;
  const others = [...title].filter(([other]) => other !== id);
  const target = others.some(([other]) => other === to) ? to : "";
  const links = edges.filter((e) => e.source === id || e.target === id);

  return (
    <div ref={panel} tabIndex={-1} className="flex flex-col gap-3">
      <h2 dir="auto" className="text-13 font-semibold wrap-anywhere">
        {title.get(id)}
      </h2>
      {Config && (
        <Config
          key={id}
          nodeId={id}
          type={selected.type!}
          config={selected.data.config ?? {}}
          onChange={(patch) => store.getState().updateConfig(id, patch)}
          vocabulary={vocabulary}
        />
      )}
      <h3 className="text-xs text-muted">Connections</h3>
      {links.length === 0 ? (
        <p className="text-13">Not connected.</p>
      ) : (
        <ul aria-label="Connections" className="flex flex-col gap-1">
          {links.map((edge) => {
            const text =
              edge.source === id
                ? `To ${title.get(edge.target) ?? edge.target}`
                : `From ${title.get(edge.source) ?? edge.source}`;
            return (
              <li key={edge.id} className="flex items-center gap-2 text-13">
                <span dir="auto" className="min-w-0 flex-1 wrap-anywhere">
                  {text}
                </span>
                <Button
                  size="sm"
                  aria-label={`Disconnect: ${text}`}
                  onClick={() => {
                    store.getState().disconnect(edge.id);
                    panel.current?.focus();
                  }}
                >
                  Disconnect
                </Button>
              </li>
            );
          })}
        </ul>
      )}
      {others.length > 0 && (
        <div className="flex flex-col gap-2">
          <Field label="Connect to">
            <Select
              className="w-full"
              value={target}
              onChange={(event) => setTo(event.target.value)}
            >
              <option value="">Choose a node</option>
              {others.map(([other, name]) => (
                <option key={other} value={other}>
                  {name}
                </option>
              ))}
            </Select>
          </Field>
          <Button
            size="sm"
            disabled={!target}
            onClick={() => {
              if (store.getState().connect(rules, id, target)) return;
              setTo("");
              panel.current?.focus();
            }}
          >
            Connect
          </Button>
        </div>
      )}
    </div>
  );
}
