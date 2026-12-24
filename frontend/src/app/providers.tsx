"use client";

import { QueryClientProvider } from "@tanstack/react-query";
import { useEffect, type ReactNode } from "react";
import { Toaster } from "sonner";

import { getQueryClient } from "@/lib/api/query-client";

/** Sonner's colours and font, taken from our tokens so that both themes work. */
const TOAST_COLORS = {
  "--normal-bg": "var(--surface)",
  "--normal-text": "var(--fg)",
  "--normal-border": "var(--border-strong)",
  fontFamily: "var(--font-geist-sans), system-ui, sans-serif",
} as React.CSSProperties;

/**
 * A page that was left can be kept whole for the Back button, with its query cache, and shown
 * again without asking the server: after signing out, that is the last user's data. Loading it
 * again meets `proxy.ts` and the API.
 */
function useReloadWhenRestored() {
  useEffect(() => {
    const restored = (event: PageTransitionEvent) => {
      if (event.persisted) window.location.reload();
    };
    window.addEventListener("pageshow", restored);
    return () => window.removeEventListener("pageshow", restored);
  }, []);
}

export function Providers({ children }: { children: ReactNode }) {
  useReloadWhenRestored();
  return (
    <QueryClientProvider client={getQueryClient()}>
      {children}
      <Toaster
        closeButton
        position="bottom-right"
        style={TOAST_COLORS}
        toastOptions={{
          classNames: { description: "text-muted! font-mono break-all" },
        }}
      />
    </QueryClientProvider>
  );
}
