// covers: F-UI-43, F-UI-44, F-UI-45, F-UI-46, F-UI-47, F-UI-48, F-UI-49, F-UI-50, F-UI-51
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { useState, type ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ConfigPanel } from "@/components/builder/config/panel";
import { BuilderContext, type BuilderEnv } from "@/components/builder/context";
import { createBuilderStore } from "@/components/builder/store";
import type { NodeType } from "@/components/builder/types";
import type { Vocabulary } from "@/lib/api/types";
import { buildLinearGraph } from "@/lib/pipeline-graph";
import type { Config } from "@/lib/technique-ops";
import { json } from "@/test/fixtures/auth";
import rules from "@/test/fixtures/pipeline-rules.json";
import { renderWithClient } from "@/test/render";

const technique = (id: string, extra: object = {}) => ({
  id,
  label: id,
  description: `About ${id}.`,
  available: true,
  reason: null,
  origin: "registry",
  needs_llm: false,
  needs_embedder: false,
  ...extra,
});

const model = (id: string, provider: string, extra: object = {}) =>
  technique(id, {
    catalogue: {
      id,
      provider,
      name: id,
      dimensions: 384,
      quality_tier: "baseline",
      cost_per_million_tokens: null,
      price_verified: false,
      available: true,
      unavailable_reason: null,
      ...extra,
    },
  });

const vocabulary = {
  stages: {
    chunking: [
      technique("recursive", { params: ["chunk_size", "overlap"] }),
      technique("semantic", { params: ["chunk_size"] }),
    ],
    embedding: [
      model("hash-384", "retrivex"),
      model("small", "openai", {
        available: false,
        unavailable_reason: "no key",
      }),
      model("large", "openai", { cost_per_million_tokens: 0.13 }),
    ],
    retrieval: [technique("hybrid"), technique("semantic"), technique("hyde")],
    reranking: [technique("bm25"), technique("cross_encoder")],
  },
  node_types: [
    ["chunker", "recursive"],
    ["retriever", "hybrid"],
    ["reranker", "bm25"],
  ].map(([type, primary]) => ({
    type,
    config_schema: { properties: { primary: { default: primary } } },
  })),
  defaults: { chunk_size: 512, overlap: 50, embedding_model: "hash-384" },
  llm: { configured: false, default_model: null, models: [] },
  limits: { max_upload_mb: 1, zip_max_total_mb: 2, zip_max_entries: 4 },
  file_types: { ".txt": "txt" },
} as unknown as Vocabulary;

const posted: string[] = [];

beforeEach(() => {
  posted.length = 0;
  vi.stubGlobal("fetch", async (request: Request) => {
    const { pathname } = new URL(request.url);
    if (pathname === "/api/v1/rerank/methods") {
      return json({
        default_method: "bm25",
        methods: [
          { name: "bm25", models: [], default_model: null },
          {
            name: "cross_encoder",
            models: ["mini"],
            default_model: "mini",
          },
        ],
      });
    }
    if (pathname === "/api/v1/vocabulary") return json(vocabulary);
    return json({ items: [], total: 0 });
  });
});

afterEach(() => vi.unstubAllGlobals());

/** The panel of one node of a full pipeline, over a real store. */
function open(
  type: NodeType,
  config: Config = {},
  words: Vocabulary = vocabulary,
) {
  const graph = buildLinearGraph({ [type]: config });
  const store = createBuilderStore({
    id: "p",
    name: "P",
    project_id: "j",
    ...graph,
  });
  const id = `${type}-1`;
  const env: BuilderEnv = {
    store,
    rules,
    vocabulary: words,
    openGuide: () => {},
  };
  function Panel(): ReactElement {
    const [, draw] = useState(0);
    store.subscribe(() => draw((n) => n + 1));
    const node = store.getState().nodes.find((n) => n.id === id)!;
    return (
      <ConfigPanel
        nodeId={id}
        type={type}
        config={node.data.config ?? {}}
        onChange={(patch) => store.getState().updateConfig(id, patch)}
        vocabulary={words}
      />
    );
  }
  renderWithClient(
    <BuilderContext value={env}>
      <Panel />
    </BuilderContext>,
  );
  return () => store.getState().nodes.find((n) => n.id === id)!.data.config;
}

const field = (name: string | RegExp) =>
  screen.getByLabelText(name, { selector: "input, select, textarea" });
const set = (name: string | RegExp, value: string) =>
  fireEvent.change(field(name), { target: { value } });

describe("node forms", () => {
  it("takes the provider's first available model, and none for the server's", () => {
    const config = open("embedder");
    expect(field("Provider")).toHaveDisplayValue("Server default (hash-384)");
    expect(screen.getByText("Auto")).toBeInTheDocument();
    set("Provider", "openai");
    expect(config()).toEqual({ model: "large" });
    expect(
      screen.getByText("$0.13 per 1M tokens, price not verified"),
    ).toBeInTheDocument();
    expect(screen.queryByText("Auto")).not.toBeInTheDocument();
    set("Provider", "");
    expect(config()).toEqual({ model: null });
    expect(screen.getByText("Free")).toBeInTheDocument();
  });

  it("shows alpha only for hybrid", () => {
    const config = open("retriever");
    expect(field(/^Alpha.*(?<!slider)$/)).toHaveValue(0.7);
    set("Strategy", "semantic");
    expect(config()?.primary).toBe("semantic");
    expect(screen.queryByLabelText(/Alpha/)).not.toBeInTheDocument();
  });

  it("removes an added rewrite that a strategy of its own excludes, and says so", () => {
    const config = open("retriever", { augmentation: "multi_query" });
    set("Strategy", "hyde");
    expect(config()).toMatchObject({ primary: "hyde", augmentation: null });
    expect(screen.getByRole("status")).toHaveTextContent("was removed");
    expect(field("Question rewrite")).toBeDisabled();
  });

  it("shows a stored rewrite that clashes with the strategy, to be removed", () => {
    const config = open("retriever", {
      primary: "multi_query",
      augmentation: "hyde",
    });
    expect(field("Question rewrite")).toBeEnabled();
    expect(field("Question rewrite")).toHaveValue("hyde");
    set("Question rewrite", "");
    expect(config()).toMatchObject({ augmentation: null });
    expect(field("Question rewrite")).toBeDisabled();
  });

  it("takes text a number field cannot read for an error, not for Auto", () => {
    const config = open("retriever", { top_k: 8 });
    const input = field("Results (top K)");
    // A browser reports "" for text it cannot parse, such as "8e".
    Object.defineProperty(input, "validity", { value: { badInput: true } });
    fireEvent.change(input, { target: { value: "" } });
    expect(config()).toMatchObject({ top_k: 8 });
    expect(screen.getByText(/Not applied/)).toBeInTheDocument();
  });

  it("says so for unreadable text typed into an empty field, on leaving it", () => {
    open("retriever");
    const input = field("Results (top K)");
    Object.defineProperty(input, "validity", { value: { badInput: true } });
    fireEvent.focusOut(input);
    expect(screen.getByText(/Not applied/)).toBeInTheDocument();
  });

  it("refuses to keep more results than are reranked", () => {
    const config = open("reranker", { top_n: 10, top_k: 5 });
    set("Results to keep (top K)", "11");
    expect(config()).toEqual({ top_n: 10, top_k: 5 });
    expect(screen.getByText(/keep 10 or fewer.*Not applied/)).toBeInTheDocument();
    set("Candidates to rerank (top N)", "4");
    expect(config()).toEqual({ top_n: 10, top_k: 5 });
    // What was refused is taken as soon as the other field allows it.
    set("Results to keep (top K)", "3");
    expect(config()).toEqual({ top_n: 4, top_k: 3 });
    expect(screen.queryByText(/Not applied/)).not.toBeInTheDocument();
  });

  it("has a model field only for the methods that take one, and drops it with the method", async () => {
    const config = open("reranker");
    expect(screen.queryByLabelText("Model")).not.toBeInTheDocument();
    set("Method", "cross_encoder");
    await waitFor(() =>
      expect(screen.getByRole("option", { name: "mini" })).toBeInTheDocument(),
    );
    set("Model", "mini");
    expect(config()?.model).toBe("mini");
    set("Method", "bm25");
    expect(config()).toMatchObject({ primary: "bm25", model: null });
    expect(screen.getByText(/were removed/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Model")).not.toBeInTheDocument();
  });

  it("keeps a chunk size out of the node until its overlap fits", () => {
    const config = open("chunker", { chunk_size: 400, overlap: 200 });
    set("Chunk size (characters)", "64");
    expect(config()).toEqual({ chunk_size: 400, overlap: 200 });
    expect(screen.getByText(/at most half the size/)).toBeInTheDocument();
    set("Overlap (characters)", "10");
    expect(config()).toEqual({ chunk_size: 64, overlap: 10 });
  });

  it("says so when it changes a setting the method does not show", () => {
    const config = open("chunker", { primary: "semantic", overlap: 50 });
    set("Chunk size (characters)", "64");
    expect(config()).toMatchObject({ chunk_size: 64, overlap: 0 });
    expect(screen.getByText(/was set to 0/)).toBeInTheDocument();
  });

  it("keeps one document list however often the choice changes", async () => {
    open("source", { mode: "project", document_ids: [] });
    for (let turn = 0; turn < 2; turn += 1) {
      fireEvent.click(screen.getByLabelText("Chosen documents"));
      await screen.findByText("This project has no documents yet.");
      expect(
        screen.getAllByRole("group", { name: "Documents" }),
      ).toHaveLength(1);
      fireEvent.click(screen.getByLabelText("All project documents"));
      expect(screen.queryByRole("group", { name: "Documents" })).toBeNull();
    }
    expect(screen.getAllByText("Add documents")).toHaveLength(1);
  });

  it("records nothing for an upload that fails", async () => {
    const sent: { onerror?: () => void }[] = [];
    vi.stubGlobal(
      "XMLHttpRequest",
      class {
        upload = {};
        onerror?: () => void;
        open() {}
        setRequestHeader() {}
        abort() {}
        send() {
          sent.push(this);
        }
      },
    );
    const config = open("source", {
      mode: "documents",
      document_ids: [],
    });
    set("Text", "secret words");
    fireEvent.click(screen.getByRole("button", { name: "Add as a text file" }));
    await waitFor(() => expect(sent).toHaveLength(1));
    sent[0].onerror!();
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(config()).toEqual({ mode: "documents", document_ids: [] });
    expect(field("Text")).toHaveValue("secret words");
  });

  it("shows the stub model and no choice when no language model is configured", () => {
    open("generator");
    expect(screen.getByText(/Offline stub model/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Model")).not.toBeInTheDocument();
  });

  it("says when a node type has no form or no output yet", () => {
    open("vector_store");
    expect(screen.getByText(/pgvector, HNSW/)).toBeInTheDocument();
    expect(screen.getByText("No preview data available yet")).toBeInTheDocument();
  });
});
