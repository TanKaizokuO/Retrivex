import { QueryClientProvider } from "@tanstack/react-query";
import { render, type RenderOptions } from "@testing-library/react";
import type { ReactElement, ReactNode } from "react";
import { vi } from "vitest";

import { makeQueryClient } from "@/lib/api/query-client";

/**
 * Renders inside a query client like the app's, without retries. `navigate` is what a 401 would
 * have done with the browser.
 */
export function renderWithClient(ui: ReactElement, options?: RenderOptions) {
  const navigate = vi.fn<(url: string) => void>();
  const client = makeQueryClient({ navigate });
  client.setDefaultOptions({
    queries: { retry: false },
    mutations: { retry: false },
  });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return { ...render(ui, { wrapper, ...options }), client, navigate };
}
