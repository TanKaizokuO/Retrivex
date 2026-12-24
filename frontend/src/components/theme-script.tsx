"use client";

import { THEME_SCRIPT } from "@/lib/theme";

/**
 * The theme script, as the Next guide on preventing flashes writes it: it runs from the server's
 * HTML, and React does not warn about a script it would never run.
 */
export function ThemeScript() {
  return (
    <script
      type={typeof window === "undefined" ? "text/javascript" : "text/plain"}
      suppressHydrationWarning
      dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }}
    />
  );
}
