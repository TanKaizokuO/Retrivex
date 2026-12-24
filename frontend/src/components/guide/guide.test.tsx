// covers: F-UI-25, F-UI-26
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useMemo, useSyncExternalStore } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { COMPARE_FULL, GuideView } from "@/components/guide/guide-view";
import {
  NOT_IN_GUIDE,
  StrategyDrawer,
} from "@/components/guide/strategy-drawer";
import type { Strategy } from "@/lib/api/types";
import { failure, json } from "@/test/fixtures/auth";
import {
  CATALOGUE,
  COHERE,
  CONTEXTUAL_CHUNKING,
  CONTEXTUAL_RERANK,
  HYBRID,
  RECURSIVE,
} from "@/test/fixtures/guide";
import { renderWithClient } from "@/test/render";

// What Next does for `useSearchParams`: it follows `pushState`, `replaceState` and Back.
const URL_CHANGED = "test:url";
function subscribe(changed: () => void) {
  window.addEventListener(URL_CHANGED, changed);
  window.addEventListener("popstate", changed);
  return () => {
    window.removeEventListener(URL_CHANGED, changed);
    window.removeEventListener("popstate", changed);
  };
}
vi.mock("next/navigation", () => ({
  useSearchParams: () => {
    const search = useSyncExternalStore(subscribe, () => window.location.search);
    return useMemo(() => new URLSearchParams(search), [search]);
  },
}));

const fetchMock = vi.fn<(request: Request) => Promise<Response>>();
const writeText = vi.fn<(text: string) => Promise<void>>();

/** The guide's endpoints over `CATALOGUE`, finding entries as the server does. */
function guide(request: Request): Response {
  const url = new URL(request.url);
  if (url.pathname === "/api/v1/guide/strategies") {
    return json({ items: CATALOGUE, total: 7, page: 1, per_page: 100 });
  }
  const [, id, pairs] =
    url.pathname.match(/^\/api\/v1\/guide\/strategies\/([^/]+)(\/pairs)?$/) ??
    [];
  const category = url.searchParams.get("category");
  const entry = CATALOGUE.find((s) => s.id === id && s.category === category);
  if (!entry) return failure(404, "not_found", "Unknown strategy");
  if (!pairs) return json(entry);
  const found: Strategy[] = entry === RECURSIVE ? [HYBRID] : [RECURSIVE];
  return json({ items: found });
}

function visit(search: string) {
  window.history.replaceState(null, "", `/guide${search}`);
}

const asked = () =>
  fetchMock.mock.calls.map(([request]) => new URL(request.url).pathname);

const originals = {
  push: window.history.pushState,
  replace: window.history.replaceState,
};

beforeEach(() => {
  for (const name of ["pushState", "replaceState"] as const) {
    const real = window.history[name].bind(window.history);
    window.history[name] = (...args) => {
      real(...args);
      act(() => {
        window.dispatchEvent(new Event(URL_CHANGED));
      });
    };
  }
  visit("");
  fetchMock.mockImplementation(async (request) => guide(request));
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  window.history.pushState = originals.push;
  window.history.replaceState = originals.replace;
  fetchMock.mockReset();
  writeText.mockReset();
  vi.unstubAllGlobals();
});

async function open() {
  const user = userEvent.setup();
  // After `setup`, which puts its own clipboard on the navigator.
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText },
  });
  const view = renderWithClient(<GuideView />);
  await screen.findByRole("button", { name: "Recursive" });
  return { ...view, user };
}

const card = (name: string) => screen.queryByRole("button", { name });

describe("guide page", () => {
  it("asks only for the public guide", async () => {
    await open();
    expect(asked()).toEqual(["/api/v1/guide/strategies"]);
  });

  it("filters the cards as the search is typed", async () => {
    const { user } = await open();
    await user.type(screen.getByLabelText("Search"), "PARAGRAPHS");
    expect(card("Recursive")).toBeInTheDocument();
    expect(card("Fixed-Size")).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /^Chunking\s*1$/ })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /^Retrieval\s*0$/ })).toBeInTheDocument();

    await user.type(screen.getByLabelText("Search"), "zzz");
    expect(
      screen.getByText("No strategies match your filters."),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(card("Fixed-Size")).toBeInTheDocument();
  });

  it("picks the tab from the URL and keeps an unavailable strategy with its reason", async () => {
    visit("?category=reranking");
    const user = userEvent.setup();
    renderWithClient(<GuideView />);
    const cohere = await screen.findByRole("button", { name: "Cohere Rerank" });
    expect(cohere).toHaveAccessibleDescription(
      /Unavailable: No Cohere API key is set\./,
    );
    await user.click(screen.getByRole("tab", { name: /^Retrieval/ }));
    expect(window.location.search).toBe("?category=retrieval");
    expect(card("Hybrid")).toBeInTheDocument();
  });

  it("compares up to three and explains why a fourth is not added", async () => {
    const { user } = await open();
    await user.click(
      screen.getByRole("button", { name: "Compare strategies" }),
    );
    await user.click(card("Recursive")!);
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    await user.click(card("Contextual Chunking")!);

    const table = screen.getByRole("table");
    expect(
      within(table)
        .getAllByRole("rowheader")
        .map((th) => th.textContent),
    ).toEqual([
      "Summary",
      "Complexity",
      "Latency",
      "Cost",
      "Accuracy tier",
      "Requires LLM",
      "Requires GPU",
      "Tradeoffs",
      "Pro tip",
      "When to use",
      "Best for",
    ]);

    await user.click(card("Fixed-Size")!);
    await user.click(card("Paragraph")!);
    expect(screen.getByText(COMPARE_FULL)).toHaveAttribute("role", "status");
    expect(card("Paragraph")).toHaveAttribute("aria-pressed", "false");
    expect(card("Fixed-Size")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("3 of 3 selected")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: "Remove Fixed-Size (Chunking)" }),
    );
    expect(screen.queryByText(COMPARE_FULL)).not.toBeInTheDocument();
    await user.click(card("Paragraph")!);
    expect(card("Paragraph")).toHaveAttribute("aria-pressed", "true");

    await user.click(screen.getByRole("button", { name: "Stop comparing" }));
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "Compare strategies" }),
    );
    expect(screen.getByText("0 of 3 selected")).toBeInTheDocument();
  });

  it("shows a failed load with the server's message, and Retry asks again", async () => {
    fetchMock.mockImplementationOnce(async () =>
      failure(500, "internal_error", "The guide could not be read."),
    );
    const user = userEvent.setup();
    renderWithClient(<GuideView />);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The guide could not be read.",
    );
    expect(screen.queryByRole("tab")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(
      await screen.findByRole("button", { name: "Recursive" }),
    ).toBeInTheDocument();
  });

  it("opens the drawer from a card, follows a pair and goes back", async () => {
    visit("?category=chunking");
    const { user } = await open();
    await user.click(card("Recursive")!);
    expect(window.location.search).toBe("?category=chunking&strategy=recursive");
    const drawer = screen.getByRole("dialog");
    expect(
      await within(drawer).findByText("Tradeoffs of recursive."),
    ).toBeInTheDocument();

    await user.click(
      await within(drawer).findByRole("button", { name: "Hybrid" }),
    );
    expect(window.location.search).toBe("?category=retrieval&strategy=hybrid");
    expect(
      await within(drawer).findByText("Tradeoffs of hybrid."),
    ).toBeInTheDocument();

    act(() => window.history.back());
    await waitFor(() =>
      expect(drawer).toHaveAccessibleName(RECURSIVE.name),
    );

    // Closing from the second strategy leaves no drawer entry to come back to.
    await user.click(
      await within(drawer).findByRole("button", { name: "Hybrid" }),
    );
    await user.keyboard("{Escape}");
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(window.location.search).toBe("?category=chunking");
    await waitFor(() => expect(card("Recursive")).toHaveFocus());
  });

  it("opens a shared link and closes it onto its tab", async () => {
    visit("?category=reranking&strategy=contextual");
    const user = userEvent.setup();
    renderWithClient(<GuideView />);
    const drawer = await screen.findByRole("dialog");
    expect(
      await within(drawer).findByText("Guidance for contextual."),
    ).toBeInTheDocument();
    expect(drawer).toHaveAccessibleName(CONTEXTUAL_RERANK.name);
    await user.click(within(drawer).getByRole("button", { name: "Close" }));
    expect(window.location.search).toBe("?category=reranking");
    expect(
      await screen.findByRole("button", { name: "Contextual Rerank" }),
    ).toBeInTheDocument();
  });

  // `..` in the path would reach another route, so nothing is asked for it.
  it.each([
    ["nope", ["/api/v1/guide/strategies/nope"]],
    ["..", []],
  ])("says that %s is not in the guide, and closes", async (id, expected) => {
    const search = `?category=chunking&strategy=${id}`;
    visit(search);
    const user = userEvent.setup();
    renderWithClient(<GuideView />);
    const drawer = await screen.findByRole("dialog");
    expect(await within(drawer).findByText(NOT_IN_GUIDE)).toBeInTheDocument();
    expect(within(drawer).queryByRole("alert")).not.toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(
      asked().filter((path) => path !== "/api/v1/guide/strategies"),
    ).toEqual(expected);
  });

  it("ignores an unknown category", async () => {
    visit("?category=bogus&strategy=recursive");
    await open();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /^Chunking\s*4$/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });
});

describe("StrategyDrawer", () => {
  const props = { onClose: () => {}, onSelect: () => {} };

  it("shows the last strategy asked for, whatever answers first", async () => {
    let answerFirst = () => {};
    fetchMock.mockImplementation(async (request) => {
      if (request.url.includes("/recursive?")) {
        await new Promise<void>((resolve) => {
          answerFirst = resolve;
        });
      }
      return guide(request);
    });
    const view = renderWithClient(
      <StrategyDrawer {...props} strategy={RECURSIVE} />,
    );
    await waitFor(() => expect(asked()).toHaveLength(1));
    view.rerender(<StrategyDrawer {...props} strategy={CONTEXTUAL_CHUNKING} />);
    await screen.findByText("Guidance for contextual.");
    await act(async () => answerFirst());
    expect(screen.getByRole("dialog")).toHaveAccessibleName(
      "Contextual Chunking",
    );
    expect(screen.queryByText("Guidance for recursive.")).toBeNull();
  });

  it("shows why a strategy is unavailable", async () => {
    renderWithClient(<StrategyDrawer {...props} strategy={COHERE} />);
    expect(
      await screen.findByText("Unavailable: No Cohere API key is set."),
    ).toBeInTheDocument();
  });

  it("copies the example config, and says when it cannot", async () => {
    const user = userEvent.setup();
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    renderWithClient(<StrategyDrawer {...props} strategy={RECURSIVE} />);
    await user.click(await screen.findByRole("button", { name: "Copy" }));
    expect(writeText).toHaveBeenCalledWith(
      JSON.stringify(RECURSIVE.example_config, null, 2),
    );
    writeText.mockRejectedValueOnce(new Error("refused"));
    await user.click(screen.getByRole("button", { name: "Copied" }));
    expect(
      await screen.findByRole("button", { name: "Copy failed" }),
    ).toBeInTheDocument();
  });
});
