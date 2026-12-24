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

export type DialogProps = Omit<
  ComponentProps<typeof Radix.Content>,
  "title" | "children"
> & {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: ReactNode;
  description?: ReactNode;
  size?: "sm" | "md" | "lg";
  footer?: ReactNode;
  children?: ReactNode;
};

const WIDTHS = { sm: "max-w-100", md: "max-w-140", lg: "max-w-200" };

/** A modal dialog. The first control inside gets the focus; Escape closes it. */
export function Dialog({
  open,
  onOpenChange,
  title,
  description,
  size = "md",
  footer,
  className,
  children,
  ...props
}: DialogProps) {
  useCloseOnHide(open, () => onOpenChange(false));
  const focus = useReturnFocus();
  return (
    <Radix.Root open={open} onOpenChange={onOpenChange}>
      <Radix.Portal>
        <Radix.Overlay className={SCRIM} />
        <Radix.Content
          {...(description ? {} : { "aria-describedby": undefined })}
          {...focus}
          onInteractOutside={keepForToasts}
          {...props}
          className={cn(
            "fixed top-1/2 left-1/2 z-50 flex max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] -translate-x-1/2 -translate-y-1/2 flex-col rounded-md border border-border bg-surface shadow-overlay",
            WIDTHS[size],
            className,
          )}
        >
          <div className="flex flex-col gap-1 py-4 pr-12 pl-4">
            <Radix.Title className="text-base font-semibold break-words">
              {title}
            </Radix.Title>
            {description ? (
              <Radix.Description className="text-muted">
                {description}
              </Radix.Description>
            ) : null}
          </div>
          <div className="min-h-0 overflow-y-auto px-4 pb-4 break-words">{children}</div>
          {footer ? (
            <div className="flex flex-wrap justify-end gap-2 border-t border-border p-4">
              {footer}
            </div>
          ) : null}
          {/* Last in the DOM, so the content is what gets the focus first. */}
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
