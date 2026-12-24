"use client";

import { GeistMono } from "geist/font/mono";
import { GeistSans } from "geist/font/sans";

import { ErrorState } from "@/components/states";
import { storedTheme } from "@/lib/theme";

import "./globals.css";

/** The root layout itself failed: this replaces it, so it brings its own styles and theme. */
export default function GlobalError({
  error,
  retry,
}: {
  error: unknown;
  retry: () => void;
}) {
  const theme = typeof window === "undefined" ? "system" : storedTheme();
  return (
    <html
      lang="en"
      data-theme={theme === "system" ? undefined : theme}
      className={`${GeistSans.variable} ${GeistMono.variable} antialiased`}
      suppressHydrationWarning
    >
      <body>
        <title>Something went wrong | Retrivex</title>
        <main className="page pt-8">
          <h1 className="mb-4 text-xl font-semibold">Something went wrong</h1>
          <ErrorState error={error} onRetry={retry} />
        </main>
      </body>
    </html>
  );
}
