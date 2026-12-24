"use client";

import { X } from "lucide-react";
import { Dialog as Radix } from "radix-ui";
import type { ComponentProps, ReactNode } from "react";

import {
  keepForToasts,
  SCRIM,
  useCloseOnHide,
  useReturnFocus,
} from "@/components/ui/overlay";
import { cn } from "@/lib/utils";

export type DrawerProps = Omit<
  ComponentProps<typeof Radix.Content>,
  "title" | "children"
> & {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: ReactNode;
  children?: ReactNode;
};

/** A dialog on the right side: 420 px, the full width under 480 px. */
export function Drawer({
  open,
  onOpenChange,
  title,
  className,
  children,
  ...props
}: DrawerProps) {
  useCloseOnHide(open, () => onOpenChange(false));
  const focus = useReturnFocus();
  return (
    <Radix.Root open={open} onOpenChange={onOpenChange}>
      <Radix.Portal>
        <Radix.Overlay className={SCRIM} />
        <Radix.Content
          aria-describedby={undefined}
          {...focus}
          onInteractOutside={keepForToasts}
          {...props}
          className={cn(
            "fixed inset-y-0 right-0 z-50 flex w-105 flex-col border-l border-border bg-surface shadow-overlay max-[480px]:w-full",
            className,
          )}
        >
          <Radix.Title className="py-4 pr-12 pl-4 text-base font-semibold break-words">
            {title}
          </Radix.Title>
          <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-4 break-words">
            {children}
          </div>
          <Radix.Close
            aria-label="Close"
            className="absolute top-3 right-3 inline-flex size-7 cursor-pointer items-center justify-center rounded-sm text-muted hover:bg-sunken hover:text-fg"
          >
            <X size={16} aria-hidden />
          </Radix.Close>
        </Radix.Content>
      </Radix.Portal>
    </Radix.Root>
  );
}
