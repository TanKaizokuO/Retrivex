/**
 * The state of one pipeline on the canvas, with its undo history. One store per pipeline id, made
 * by the component that shows it: nothing is shared through this module and nothing is written to
 * browser storage. Selection, measurements and run states are not history and are not saved.
 */
import { createStore } from "zustand/vanilla";

import { edgeId, toFlow, toGraph } from "@/components/builder/graph-adapter";
import type {
  BuilderEdge,
  BuilderNode,
  BuilderSource,
  NodeRunState,
  NodeType,
} from "@/components/builder/types";
import type { components } from "@/lib/api/schema";
import type { PipelineRules } from "@/lib/api/types";
import { connectionProblem } from "@/lib/connection-rules";
import type { PipelineGraph, PipelineSettings } from "@/lib/pipeline-graph";
import {
  MAX_TECHNIQUES,
  addTechnique,
  removeTechnique,
  setPrimaryTechnique,
  techniqueList,
  toggleTechnique,
  type Config,
  type TechniqueContext,
} from "@/lib/technique-ops";

export type Report = components["schemas"]["ValidationOut"];

export const HISTORY_LIMIT = 50;
/** Edits of the same thing closer together than this are one history entry. */
export const COALESCE_MS = 500;
export const UNTITLED = "Untitled Pipeline";

type Edges = ReturnType<typeof toGraph>["edges"];

/** What `dirty` compares: what a save would send. */
export interface Saved {
  name: string;
  settings: PipelineSettings;
  nodes: ReturnType<typeof toGraph>["nodes"];
  edges: Edges;
}

interface Snapshot {
  nodes: BuilderNode[];
  edges: BuilderEdge[];
  /** Only for a graph replacement: the settings it changed, as they were. */
  settings?: Record<string, unknown>;
  /** Only for a replacement that also renamed the pipeline. */
  name?: string;
}

export interface BuilderState {
  pipelineId: string;
  projectId: string | null;
  name: string;
  settings: PipelineSettings;
  nodes: BuilderNode[];
  edges: BuilderEdge[];
  selectedId: string | null;
  past: Snapshot[];
  future: Snapshot[];
  dirty: boolean;
  /** The stored version that what is shown was loaded as or saved as. */
  version?: number;
  /**
   * The server's graph changed while there was something here to lose: edits not saved, or an
   * undone step. What is here is kept.
   */
  stale: boolean;
  /** The version of the copy kept aside while `stale`. */
  otherVersion?: number;
  /** Why the last save failed; gone once a save succeeds or the other version is loaded. */
  saveError: unknown;
  /** A version saved elsewhere replaced what was shown, and nothing was edited since. */
  tookOver: boolean;
  runStates: Record<string, NodeRunState>;
  previews: Record<string, unknown>;
  /** The run being shown under the canvas. */
  runId: string | null;
  /** The version it ran, once its record was read. */
  runVersion?: number;
  /** A run whose graph was replaced: it says nothing about the nodes shown now. */
  unmappedRun: string | null;
  /** How often the whole graph was replaced. */
  replaced: number;
  /** What the last check of the graph found; null before one and when it failed. */
  report: Report | null;
  /** Why the last check of this graph failed, when it did. */
  checkError: unknown;
  /** How often the check was asked for again. */
  checks: number;
  /** The last refusal, to be shown. */
  notice: string | null;
  /** The node added last, for the canvas to bring into view. */
  lastAdded: string | null;

  addNode: (
    type: NodeType,
    id: string,
    position: { x: number; y: number },
  ) => void;
  removeNode: (id: string) => void;
  /** Returns why it was refused, or null when the edge was added. */
  connect: (
    rules: PipelineRules,
    source: string,
    target: string,
  ) => string | null;
  disconnect: (edge: string) => void;
  /** React Flow's node changes, already applied: measurements, selection and positions. */
  applyNodes: (nodes: BuilderNode[]) => void;
  /** React Flow's edge changes, already applied: only selection. */
  applyEdges: (edges: BuilderEdge[]) => void;
  beginMove: () => void;
  moveEnd: () => void;
  select: (id: string | null) => void;
  updateConfig: (id: string, patch: Config) => void;
  addTechnique: (
    node: string,
    technique: string,
    context: TechniqueContext,
  ) => void;
  toggleTechnique: (
    node: string,
    technique: string,
    context: TechniqueContext,
  ) => void;
  setPrimaryTechnique: (
    node: string,
    technique: string,
    context: TechniqueContext,
  ) => void;
  removeTechnique: (
    node: string,
    technique: string,
    context: TechniqueContext,
  ) => void;
  /** The whole graph becomes this one, with `name` when one is given. One undo entry. */
  replaceGraph: (graph: PipelineGraph, name?: string) => void;
  /**
   * The settings of `graph` go onto the node of the same type; missing types are added, and no type
   * is added twice. A node added between two connected ones is put between them. One undo entry.
   */
  mergeGraph: (graph: PipelineGraph, rules: PipelineRules) => void;
  clear: () => void;
  undo: () => void;
  redo: () => void;
  setName: (name: string) => void;
  setSettings: (patch: Partial<PipelineSettings>) => void;
  /**
   * `sent` is what the save sent, not what is on the canvas now, so that edits made meanwhile stay
   * dirty. `response` is the server's answer: with it, the next refetch is known to be that save.
   */
  markSaved: (sent: Partial<Saved>, response?: BuilderSource) => void;
  /** A save is being sent: should its answer be lost, the server's copy of it is still known. */
  noteSent: (sent: Saved) => void;
  saveFailed: (error: unknown) => void;
  /**
   * Takes over a newer copy from the server when there is nothing here to lose. With edits or an
   * undone step here the copy is kept aside, and taken over as soon as they are gone. A copy of
   * what was last sent or of what is shown counts as saved; an older one changes nothing.
   */
  syncServer: (pipeline: BuilderSource) => void;
  /** Drops the edits for the copy kept aside. */
  takeServer: () => void;
  setRunState: (node: string, state: NodeRunState) => void;
  resetRun: () => void;
  setPreview: (node: string, preview: unknown) => void;
  follow: (runId: string | null) => void;
  /** What the followed run says about the nodes, replacing what an earlier one said. */
  showRun: (
    states: Record<string, NodeRunState>,
    previews: Record<string, unknown>,
    version?: number,
  ) => void;
  setReport: (report: Report | null, error?: unknown) => void;
  /** Asks the server to check the same graph once more. */
  checkAgain: () => void;
  setNotice: (notice: string | null) => void;
}

/** JSON with sorted keys, so that two equal values give one string. */
function stable(value: unknown): string {
  return JSON.stringify(value, (_, v: unknown) =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(
          Object.entries(v).sort(([a], [b]) => (a < b ? -1 : 1)),
        )
      : v,
  );
}

/** Order is not part of a graph, and an edge is its two ends. */
export function fingerprint({ name, settings, nodes, edges }: Saved): string {
  return stable({
    name,
    settings: { ...settings, origin: settings.origin ?? null },
    nodes: nodes
      .map((node) => ({ ...node, label: node.label ?? null }))
      .sort((a, b) => (a.id < b.id ? -1 : 1)),
    edges: edges.map((edge) => edgeId(edge.source, edge.target)).sort(),
  });
}

/** The default the server fills into a node's setting that is not sent. */
export type Defaults = (type: NodeType, key: string) => unknown;

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** What a default of the server looks like when the schema names none. */
const isEmpty = (value: unknown) =>
  value === null ||
  (Array.isArray(value) && value.length === 0) ||
  (isObject(value) && Object.keys(value).length === 0);

/**
 * Whether `stored` is `sent` as the server keeps it: equal in everything sent, and holding a
 * default wherever it says more than was sent.
 */
function keeps(
  stored: unknown,
  sent: unknown,
  fallback: (key: string) => unknown = () => undefined,
): boolean {
  if (Array.isArray(sent)) {
    return (
      Array.isArray(stored) &&
      stored.length === sent.length &&
      sent.every((value, at) => keeps(stored[at], value))
    );
  }
  if (!isObject(sent)) return stored === sent;
  if (!isObject(stored)) return false;
  return Object.keys({ ...stored, ...sent }).every((key) => {
    if (sent[key] !== undefined) return keeps(stored[key], sent[key]);
    return (
      isEmpty(stored[key]) || stable(stored[key]) === stable(fallback(key))
    );
  });
}

/** The server's defaults of the graph's settings. */
const SETTINGS_DEFAULTS: Record<string, unknown> = { queries_per_month: 1000 };

function isCopyOf(stored: Saved, sent: Saved, defaults: Defaults): boolean {
  if (stored.name !== sent.name) return false;
  const nodes = new Map(sent.nodes.map((node) => [node.id, node]));
  return (
    stored.nodes.length === sent.nodes.length &&
    stored.edges.length === sent.edges.length &&
    keeps(
      stored.settings,
      sent.settings,
      (key) => SETTINGS_DEFAULTS[key],
    ) &&
    stored.nodes.every((node) => {
      const own = nodes.get(node.id);
      return (
        own !== undefined &&
        own.type === node.type &&
        (node.label ?? null) === (own.label ?? null) &&
        keeps(node.position, own.position) &&
        keeps(node.config ?? {}, own.config ?? {}, (key) =>
          defaults(node.type as NodeType, key),
        )
      );
    }) &&
    stable(stored.edges.map((e) => edgeId(e.source, e.target)).sort()) ===
      stable(sent.edges.map((e) => edgeId(e.source, e.target)).sort())
  );
}

/** What a save sends. */
export function contentOf(state: {
  name: string;
  settings: PipelineSettings;
  nodes: BuilderNode[];
  edges: BuilderEdge[];
}): Saved {
  return {
    name: state.name,
    settings: state.settings,
    ...toGraph(state.nodes, state.edges),
  };
}

/** Whether one version or time is known to come before another. */
const older = (a: number | undefined, b: number | undefined) =>
  a !== undefined && b !== undefined && a < b;
const before = (a: string | undefined, b: string | undefined) =>
  Date.parse(a ?? "") < Date.parse(b ?? "");
const later = (a: string | undefined, b: string | undefined) =>
  before(a, b) ? b : a;

function fromServer(pipeline: BuilderSource) {
  const { nodes, edges } = toFlow(pipeline);
  const content = {
    name: pipeline.name,
    settings: pipeline.settings ?? {},
    nodes,
    edges,
  };
  return { ...content, saved: contentOf(content) };
}

/** A node without what React Flow adds, so that selection is never part of history. */
function plain({ id, type, position, data, measured }: BuilderNode): BuilderNode {
  return { id, type, position, data, ...(measured && { measured }) };
}

function snapshot(state: BuilderState): Snapshot {
  return {
    nodes: state.nodes.map(plain),
    edges: state.edges.map((edge) => ({ ...edge, selected: false })),
  };
}

/** The nodes of a snapshot, keeping the objects that did not change and what is selected now. */
function restoreNodes(
  nodes: BuilderNode[],
  now: BuilderNode[],
): BuilderNode[] {
  const byId = new Map(now.map((node) => [node.id, node]));
  return nodes.map((node) => {
    const live = byId.get(node.id);
    if (
      live &&
      live.type === node.type &&
      live.data === node.data &&
      live.position === node.position
    ) {
      return live;
    }
    return {
      ...node,
      selected: live?.selected ?? false,
      measured: live?.measured ?? node.measured,
    };
  });
}

function sameGraph(a: Snapshot, nodes: BuilderNode[]): boolean {
  const at = new Map(a.nodes.map((node) => [node.id, node.position]));
  return nodes.every((node) => {
    const before = at.get(node.id);
    return before?.x === node.position.x && before.y === node.position.y;
  });
}

function patchSettings(
  settings: PipelineSettings,
  patch: Record<string, unknown>,
): { settings: PipelineSettings; inverse: Record<string, unknown> } {
  const next: Record<string, unknown> = { ...settings };
  const inverse: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(patch)) {
    inverse[key] = next[key];
    if (value === undefined) delete next[key];
    else next[key] = value;
  }
  return { settings: next as PipelineSettings, inverse };
}

export function createBuilderStore(
  initial: BuilderSource,
  { defaults = () => undefined }: { defaults?: Defaults } = {},
) {
  const start = fromServer(initial);
  // Kept beside the state: they steer it and are never shown.
  let saved = start.saved;
  let savedKey = fingerprint(saved);
  let serverKey = savedKey;
  let updatedAt = initial.updated_at;
  let moving: Snapshot | null = null;
  let last: { key: string; at: number } | null = null;
  /** The server's copy that is not shown because of what would be lost here. */
  let pending:
    | (ReturnType<typeof fromServer> & { version?: number })
    | null = null;
  /** The content of a save not answered yet, or whose answer was lost. */
  let sending: Saved | null = null;

  const store = createStore<BuilderState>()((set, get) => {
    const dirtyOf = (next: Partial<BuilderState>) =>
      fingerprint(contentOf({ ...get(), ...next })) !== savedKey;

    /** Applies an edit and records what it replaces. `key` lets quick edits share one entry. */
    const edit = (
      next: Partial<BuilderState>,
      {
        key,
        before,
      }: { key?: string; before?: Snapshot } = {},
    ) => {
      const state = get();
      const now = Date.now();
      const joined =
        key !== undefined && last?.key === key && now - last.at < COALESCE_MS;
      last = key === undefined ? null : { key, at: now };
      const past = joined
        ? state.past
        : [...state.past, before ?? snapshot(state)].slice(-HISTORY_LIMIT);
      set({ ...next, past, future: [], notice: null, dirty: dirtyOf(next) });
    };

    const setConfig = (
      id: string,
      change: (config: Config) => Config,
      key?: string,
    ) => {
      const node = get().nodes.find((n) => n.id === id);
      if (!node) return;
      const config = node.data.config ?? {};
      const next = change(config);
      if (next === config) return;
      edit(
        {
          nodes: get().nodes.map((n) =>
            n === node ? { ...n, data: { ...n.data, config: next } } : n,
          ),
        },
        { key },
      );
    };

    /** One step back or forward: the same move in the two directions. */
    const travel = (from: "past" | "future", to: "past" | "future") => {
      if (moving) get().moveEnd();
      const state = get();
      const entry = state[from].at(-1);
      if (!entry) return;
      const reverse = snapshot(state);
      let settings = state.settings;
      if (entry.settings) {
        const patched = patchSettings(settings, entry.settings);
        settings = patched.settings;
        reverse.settings = patched.inverse;
      }
      const nodes = restoreNodes(entry.nodes, state.nodes);
      let name = state.name;
      if (entry.name !== undefined) {
        reverse.name = name;
        name = entry.name;
      }
      const next: Partial<BuilderState> = {
        nodes,
        edges: entry.edges,
        settings,
        name,
        selectedId: nodes.some((n) => n.id === state.selectedId)
          ? state.selectedId
          : null,
      };
      last = null;
      set({
        ...next,
        [from]: state[from].slice(0, -1),
        [to]: [...state[to], reverse],
        notice: null,
        dirty: dirtyOf(next),
      });
    };

    /**
     * After the whole graph became another one: the run being followed stays on the nodes only
     * if what is shown is the graph it ran.
     */
    const detachRun = () => {
      const { runId, runVersion, version, dirty, replaced } = get();
      const same = runVersion !== undefined && runVersion === version && !dirty;
      set({
        replaced: replaced + 1,
        ...(runId !== null && !same && { unmappedRun: runId }),
      });
    };

    const replace = (
      nodes: BuilderNode[],
      edges: BuilderEdge[],
      settings: PipelineSettings | undefined,
      name?: string,
    ) => {
      const state = get();
      const patched = patchSettings(state.settings, { ...settings });
      const renamed = name !== undefined && name !== state.name;
      edit(
        {
          nodes,
          edges,
          settings: patched.settings,
          ...(renamed && { name }),
          selectedId: null,
          runStates: {},
          previews: {},
        },
        {
          before: {
            ...snapshot(state),
            settings: patched.inverse,
            ...(renamed && { name: state.name }),
          },
        },
      );
      detachRun();
    };

    return {
      pipelineId: initial.id,
      projectId: initial.project_id ?? null,
      name: start.name,
      settings: start.settings,
      nodes: start.nodes,
      edges: start.edges,
      selectedId: null,
      past: [],
      future: [],
      dirty: false,
      version: initial.version,
      stale: false,
      otherVersion: undefined,
      saveError: null,
      tookOver: false,
      runStates: {},
      previews: {},
      runId: null,
      runVersion: undefined,
      unmappedRun: null,
      replaced: 0,
      report: null,
      checkError: null,
      checks: 0,
      notice: null,
      lastAdded: null,

      addNode: (type, id, position) => {
        const node: BuilderNode = {
          id,
          type,
          position,
          data: { config: {} },
          selected: true,
        };
        edit({
          nodes: [
            ...get().nodes.map((n) =>
              n.selected ? { ...n, selected: false } : n,
            ),
            node,
          ],
          selectedId: id,
          lastAdded: id,
        });
      },

      removeNode: (id) => {
        const { nodes, edges, selectedId, runStates, previews } = get();
        if (!nodes.some((n) => n.id === id)) return;
        const rest = { ...runStates };
        delete rest[id];
        const kept = { ...previews };
        delete kept[id];
        edit({
          nodes: nodes.filter((n) => n.id !== id),
          edges: edges.filter((e) => e.source !== id && e.target !== id),
          selectedId: selectedId === id ? null : selectedId,
          runStates: rest,
          previews: kept,
        });
      },

      connect: (rules, source, target) => {
        const { nodes, edges } = get();
        const problem = connectionProblem(
          rules,
          nodes.map((n) => ({ id: n.id, type: n.type as string })),
          edges,
          { source, target },
        );
        if (problem) {
          set({ notice: problem });
          return problem;
        }
        edit({
          edges: [
            ...edges,
            { id: edgeId(source, target), source, target },
          ],
        });
        return null;
      },

      disconnect: (id) => {
        const { edges } = get();
        const next = edges.filter((e) => e.id !== id);
        if (next.length !== edges.length) edit({ edges: next });
      },

      applyNodes: (nodes) => {
        const state = get();
        const selected = nodes.find((n) => n.selected)?.id ?? null;
        const before = new Map(state.nodes.map((n) => [n.id, n.position]));
        const moved = nodes.filter((n) => {
          const at = before.get(n.id);
          return at && (at.x !== n.position.x || at.y !== n.position.y);
        });
        // A move outside a drag is an arrow key: recorded as it happens.
        if (moved.length > 0 && !moving) {
          edit(
            { nodes, selectedId: selected },
            { key: `move:${moved.map((n) => n.id).join()}` },
          );
          return;
        }
        set({ nodes, selectedId: selected });
      },

      applyEdges: (edges) => set({ edges }),

      beginMove: () => {
        moving = snapshot(get());
      },

      moveEnd: () => {
        const before = moving;
        moving = null;
        if (!before || sameGraph(before, get().nodes)) return;
        edit({}, { before });
      },

      select: (id) => {
        const { nodes, edges } = get();
        set({
          selectedId: id,
          nodes: nodes.map((n) =>
            Boolean(n.selected) === (n.id === id)
              ? n
              : { ...n, selected: n.id === id },
          ),
          edges: edges.map((e) =>
            e.selected ? { ...e, selected: false } : e,
          ),
        });
      },

      updateConfig: (id, patch) =>
        setConfig(
          id,
          (config) =>
            Object.entries(patch).every(([k, v]) => Object.is(config[k], v))
              ? config
              : { ...config, ...patch },
          `config:${id}`,
        ),

      addTechnique: (node, technique, context) =>
        setConfig(node, (c) => addTechnique(c, technique, context)),
      toggleTechnique: (node, technique, context) =>
        setConfig(node, (c) => toggleTechnique(c, technique, context)),
      setPrimaryTechnique: (node, technique, context) =>
        setConfig(node, (c) => setPrimaryTechnique(c, technique, context)),
      removeTechnique: (node, technique, context) =>
        setConfig(node, (c) => removeTechnique(c, technique, context)),

      replaceGraph: (graph, name) => {
        const { nodes, edges } = toFlow(graph);
        replace(nodes, edges, graph.settings as PipelineSettings, name);
      },

      mergeGraph: (graph, rules) => {
        const incoming = toFlow(graph);
        const nodes = [...get().nodes];
        let edges = [...get().edges];
        const ids = new Map<string, string>();
        const added = new Set<string>();
        for (const node of incoming.nodes) {
          const at = nodes.findIndex((n) => n.type === node.type);
          if (at < 0) {
            const free = !nodes.some((n) => n.id === node.id);
            const id = free ? node.id : crypto.randomUUID();
            ids.set(node.id, id);
            added.add(id);
            nodes.push({ ...node, id });
            continue;
          }
          const own = nodes[at];
          ids.set(node.id, own.id);
          nodes[at] = {
            ...own,
            data: {
              ...own.data,
              config: mergeConfig(
                own.type as string,
                own.data.config ?? {},
                node.data.config ?? {},
              ),
            },
          };
        }
        for (const edge of incoming.edges) {
          const source = ids.get(edge.source) as string;
          const target = ids.get(edge.target) as string;
          const kinds = nodes.map((n) => ({ id: n.id, type: n.type as string }));
          const fits = (among: BuilderEdge[]) =>
            !connectionProblem(rules, kinds, among, { source, target });
          let kept = edges;
          if (!fits(kept) && added.has(source)) {
            // The new node goes between the target and what fed both it and the new node.
            const fed = new Set(
              edges.filter((e) => e.target === source).map((e) => e.source),
            );
            const around = edges.filter(
              (e) => !(e.target === target && fed.has(e.source)),
            );
            if (around.length < edges.length && fits(around)) kept = around;
          }
          if (fits(kept)) {
            edges = [...kept, { id: edgeId(source, target), source, target }];
          }
        }
        replace(nodes, edges, graph.settings as PipelineSettings);
      },

      clear: () => {
        const { nodes, edges } = get();
        if (nodes.length === 0 && edges.length === 0) return;
        edit({
          nodes: [],
          edges: [],
          selectedId: null,
          runStates: {},
          previews: {},
        });
      },

      undo: () => travel("past", "future"),
      redo: () => travel("future", "past"),

      setName: (name) => {
        const next = { name: name.trim() || UNTITLED };
        set({ ...next, dirty: dirtyOf(next) });
      },

      setSettings: (patch) => {
        const next = { settings: { ...get().settings, ...patch } };
        set({ ...next, dirty: dirtyOf(next) });
      },

      markSaved: (sent, response) => {
        sending = null;
        const version = response?.version ?? get().version;
        // What was taken over meanwhile is newer than this answer.
        if (older(version, get().version)) {
          set({ saveError: null });
          return;
        }
        saved = { ...saved, ...sent };
        savedKey = fingerprint(saved);
        // A copy saved elsewhere after this one may have arrived before this answer.
        if (!pending || !older(version, pending.version)) {
          pending = null;
          if (response) {
            serverKey = fingerprint(fromServer(response).saved);
            updatedAt = later(response.updated_at, updatedAt);
          }
        }
        set({
          version,
          dirty: dirtyOf({}),
          stale: pending !== null,
          otherVersion: pending?.version,
          saveError: null,
        });
      },

      noteSent: (sent) => {
        sending = sent;
      },

      saveFailed: (saveError) => set({ saveError }),

      syncServer: (pipeline) => {
        const { version } = pipeline;
        const known = pending?.version ?? get().version;
        // An answer older than what is known here: a project change answered after a later save.
        if (
          older(version, known) ||
          (version === known && before(pipeline.updated_at, updatedAt))
        ) {
          return;
        }
        set({ projectId: pipeline.project_id ?? null });
        if (pipeline.updated_at === updatedAt) return;
        updatedAt = pipeline.updated_at;
        const next = { ...fromServer(pipeline), version };
        const key = fingerprint(next.saved);
        if (key === serverKey) {
          // The same graph, maybe under a later version: changed and changed back.
          if (pending) {
            pending.version = version;
            set({ otherVersion: version });
          } else set({ version });
          return;
        }
        serverKey = key;
        const asBefore = () => {
          pending = null;
          set({ version, stale: false, otherVersion: undefined });
        };
        // Changed elsewhere and then back: there is nothing to replace after all.
        if (key === savedKey) return asBefore();
        // The answer to a save was lost, or the same was saved elsewhere.
        const own = [sending, contentOf(get())].find(
          (content) => content && isCopyOf(next.saved, content, defaults),
        );
        if (own) {
          saved = own;
          savedKey = fingerprint(own);
          sending = null;
          asBefore();
          set({ dirty: dirtyOf({}), saveError: null });
          return;
        }
        pending = next;
        // The subscription below takes it over at once if nothing here would be lost.
        set({ stale: true, otherVersion: version });
      },

      takeServer: () => {
        const next = pending;
        if (!next) return;
        pending = null;
        sending = null;
        saved = next.saved;
        savedKey = fingerprint(saved);
        moving = null;
        last = null;
        const { selectedId } = get();
        const kept = next.nodes.some((n) => n.id === selectedId);
        set({
          name: next.name,
          settings: next.settings,
          nodes: next.nodes.map((n) =>
            n.id === selectedId ? { ...n, selected: true } : n,
          ),
          edges: next.edges,
          selectedId: kept ? selectedId : null,
          past: [],
          future: [],
          dirty: false,
          version: next.version,
          stale: false,
          otherVersion: undefined,
          saveError: null,
          tookOver: true,
          notice: null,
          runStates: {},
          previews: {},
        });
        detachRun();
      },

      setRunState: (node, state) =>
        set({ runStates: { ...get().runStates, [node]: state } }),
      resetRun: () => set({ runStates: {} }),
      setPreview: (node, preview) =>
        set({ previews: { ...get().previews, [node]: preview } }),
      follow: (runId) =>
        set({
          runId,
          ...(runId !== get().runId && { runVersion: undefined }),
        }),
      showRun: (runStates, previews, runVersion) =>
        set({
          runStates,
          previews,
          ...(runVersion !== undefined && { runVersion }),
        }),
      setReport: (report, error = null) => set({ report, checkError: error }),
      checkAgain: () => set({ checks: get().checks + 1 }),
      setNotice: (notice) => set({ notice }),
    };
  });

  store.subscribe((state) => {
    // An undone step is something to lose too: taking over empties the history.
    if (state.stale && !state.dirty && state.future.length === 0) {
      state.takeServer();
    }
    else if (state.tookOver && state.dirty) {
      store.setState({ tookOver: false });
    }
  });
  return store;
}

/** A recommended config over the one a node has, keeping the technique list's rules. */
function mergeConfig(type: string, own: Config, incoming: Config): Config {
  let next: Config = { ...own };
  const primary = incoming.primary as string | undefined;
  if (primary !== undefined && own.techniques !== undefined) {
    const context = { defaultPrimary: primary, reranker: type === "reranker" };
    const { rows } = techniqueList(next, context);
    if (!rows.some((row) => row.id === primary)) {
      // A full list gives up its last row, so that the primary is always in it.
      next = { ...next, techniques: rows.slice(0, MAX_TECHNIQUES - 1) };
      next = addTechnique(next, primary, context);
    }
    next = setPrimaryTechnique(next, primary, context);
  } else if (primary !== undefined && primary !== own.primary) {
    // Another reranker: its model and parameters were the old one's.
    if ("model" in next && type === "reranker") delete next.model;
    if ("parameters" in next) delete next.parameters;
  }
  return { ...next, ...incoming };
}

export type BuilderStore = ReturnType<typeof createBuilderStore>;
