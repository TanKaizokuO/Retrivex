import type { ComponentType, ReactNode } from "react";

import type { NodeType } from "@/components/builder/types";
import type { Vocabulary } from "@/lib/api/types";
import type { Config } from "@/lib/technique-ops";

/** What the settings form of the selected node is given. One is made per node. */
export interface NodeConfigProps {
  nodeId: string;
  type: NodeType;
  config: Config;
  /** Merged into the node's config; keys not named stay. */
  onChange: (patch: Config) => void;
  vocabulary: Vocabulary;
}

/**
 * Where later parts of the builder go without changing its layout. All are rendered inside the
 * builder, so they may use `useBuilder()`.
 */
export interface BuilderSlots {
  /** Toolbar, after the history buttons. */
  health?: ReactNode;
  /** Toolbar, after the check. */
  cost?: ReactNode;
  /** Toolbar, replaces the line that says nothing is saved. */
  save?: ReactNode;
  run?: ReactNode;
  wizard?: ReactNode;
  code?: ReactNode;
  /** Right panel, above the connections of the selected node. */
  config?: ComponentType<NodeConfigProps>;
  /** Below the canvas. */
  footer?: ReactNode;
}
