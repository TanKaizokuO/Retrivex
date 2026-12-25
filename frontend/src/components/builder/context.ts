"use client";

import { createContext, useContext } from "react";

import type { BuilderStore } from "@/components/builder/store";
import type { PipelineRules, Vocabulary } from "@/lib/api/types";
import type { StrategyRef } from "@/lib/guide";

/** What every part of one builder reads: its store and what the server allows. */
export interface BuilderEnv {
  store: BuilderStore;
  rules: PipelineRules;
  vocabulary: Vocabulary;
  openGuide: (strategy: StrategyRef) => void;
}

export const BuilderContext = createContext<BuilderEnv | null>(null);

export function useBuilder(): BuilderEnv {
  const env = useContext(BuilderContext);
  if (!env) throw new Error("useBuilder outside a builder");
  return env;
}
