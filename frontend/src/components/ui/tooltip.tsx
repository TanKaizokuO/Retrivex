"use client";

import { Tooltip as Radix } from "radix-ui";
import {
  useState,
  type ComponentProps,
  type ReactElement,
  type ReactNode,
} from "react";

import { useCloseOnHide } from "@/components/ui/overlay";
import { cn } from "@/lib/utils";

export type TooltipProps = Omit<
  ComponentProps<typeof Radix.Content>,
  "content" | "children"
> & {
  content: ReactNode;
  /** One focusable element, or keyboard users never see the tooltip. */
  children: ReactElement;
};

/** Extra help on hover and focus. Never the only place for information. */
export function Tooltip({
  content,
  children,
  className,
  ...props
}: TooltipProps) {
  const [open, setOpen] = useState(false);
  useCloseOnHide(open, () => setOpen(false));
  return (
    <Radix.Provider delayDuration={200}>
      <Radix.Root open={open} onOpenChange={setOpen}>
        <Radix.Trigger asChild>{children}</Radix.Trigger>
        <Radix.Portal>
          <Radix.Content
            sideOffset={4}
            {...props}
            className={cn(
              "z-50 max-w-64 rounded-sm border border-border bg-surface px-2 py-1 text-xs text-fg shadow-overlay",
              className,
            )}
          >
            {content}
          </Radix.Content>
        </Radix.Portal>
      </Radix.Root>
    </Radix.Provider>
  );
}
