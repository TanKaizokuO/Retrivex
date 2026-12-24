"use client";

import { useLayoutEffect, useRef } from "react";

/**
 * Closes an open overlay when its page is hidden: Next keeps pages mounted after navigation
 * (React Activity), so it would still be open on the way back. The check waits a tick, so that
 * React running the effect twice in development does not close anything.
 */
export function useCloseOnHide(open: boolean, close: () => void): void {
  const latest = useRef({ open, close });
  const shown = useRef(false);
  useLayoutEffect(() => {
    latest.current = { open, close };
  });
  useLayoutEffect(() => {
    shown.current = true;
    return () => {
      shown.current = false;
      queueMicrotask(() => {
        if (!shown.current && latest.current.open) latest.current.close();
      });
    };
  }, []);
}

/**
 * Sends the focus back to where it was when a controlled dialog closes. Radix only does that for
 * a dialog opened by its own trigger.
 */
export function useReturnFocus() {
  const previous = useRef<HTMLElement | null>(null);
  return {
    onOpenAutoFocus: () => {
      // Called before the focus moves into the dialog.
      previous.current = document.activeElement as HTMLElement | null;
    },
    onCloseAutoFocus: (event: Event) => {
      const target = previous.current;
      if (!target?.isConnected) return;
      event.preventDefault();
      target.focus();
    },
  };
}

/** A click on a toast is not a click outside the dialog. */
export function keepForToasts(event: {
  target: EventTarget | null;
  preventDefault: () => void;
}): void {
  const target = event.target as Element | null;
  if (target?.closest?.("[data-sonner-toaster]")) event.preventDefault();
}

export const SCRIM = "fixed inset-0 z-40 bg-scrim";
