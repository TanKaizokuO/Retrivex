"use client";

import { useRef, type RefObject } from "react";

/** Mark each item's button of a list with this, for the focus to move between them. */
export const ITEM_ACTIONS = "data-item-actions";

/**
 * Where the focus goes when the item that had it leaves a list: the button of the item after it,
 * else the heading. Without this it falls to the body, at the top of the page.
 */
export function useFocusAfterRemoval(
  list: RefObject<HTMLElement | null>,
  heading: RefObject<HTMLElement | null>,
) {
  const held = useRef<{
    from: HTMLElement | null;
    next: HTMLElement | null;
    removed: boolean;
  } | null>(null);

  const move = () => {
    const at = held.current;
    if (!at) return false;
    // The list may not have been redrawn yet, so `from` can still be there although it goes.
    const wanted = at.removed ? at.next : at.from;
    (wanted?.isConnected ? wanted : heading.current)?.focus();
    return true;
  };

  return {
    /** Call with the focus on the item's button, before anything is asked. */
    remember() {
      const from = document.activeElement as HTMLElement | null;
      const all = [
        ...(list.current?.querySelectorAll<HTMLElement>(`[${ITEM_ACTIONS}]`) ??
          []),
      ];
      const index = from ? all.indexOf(from) : -1;
      held.current = {
        from,
        next: index < 0 ? null : (all[index + 1] ?? null),
        removed: false,
      };
    },
    /** The item is gone from the server. */
    removed() {
      if (held.current) held.current.removed = true;
    },
    /** For the dialog that asked. */
    onCloseAutoFocus(event: Event) {
      if (move()) event.preventDefault();
    },
    /** For a removal without a dialog. Leaves a focus the user has moved meanwhile alone. */
    moveOn() {
      const at = held.current;
      if (!at) return;
      at.removed = true;
      const now = document.activeElement;
      if (now === at.from || now === document.body) move();
    },
  };
}
