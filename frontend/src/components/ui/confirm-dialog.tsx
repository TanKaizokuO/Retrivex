"use client";

import { AlertDialog as Radix } from "radix-ui";
import { useRef, useState, type ComponentProps, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import {
  SCRIM,
  useCloseOnHide,
  useReturnFocus,
} from "@/components/ui/overlay";
import { ApiError, toApiError } from "@/lib/api/errors";
import { cn } from "@/lib/utils";

export type ConfirmDialogProps = Omit<
  ComponentProps<typeof Radix.Content>,
  "title" | "children"
> & {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: ReactNode;
  body: ReactNode;
  confirmLabel: string;
  /** A rejection keeps the dialog open and is shown in it. */
  onConfirm: () => Promise<void>;
};

/**
 * Asks before something that cannot be undone. Cancel has the focus. The error is shown here, so
 * give a mutation used by `onConfirm` `meta: { silent: true }`, or it is also shown as a toast.
 */
export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  body,
  confirmLabel,
  onConfirm,
  className,
  ...props
}: ConfirmDialogProps) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [wasOpen, setWasOpen] = useState(open);
  // Which attempt an answer belongs to, and whether one is out (`pending` lags a fast click).
  const attempt = useRef(0);
  const running = useRef(false);
  const focus = useReturnFocus();
  useCloseOnHide(open, () => onOpenChange(false));

  // Every opening starts clean.
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      setPending(false);
      setError(null);
    }
  }

  const change = (next: boolean) => {
    // What has been started cannot be called back, so the dialog waits for it.
    if (!next && running.current) return;
    onOpenChange(next);
  };

  const confirm = async () => {
    if (running.current) return;
    running.current = true;
    const mine = ++attempt.current;
    setPending(true);
    setError(null);
    try {
      await onConfirm();
      if (mine === attempt.current) onOpenChange(false);
    } catch (failure) {
      if (mine === attempt.current) setError(toApiError(failure));
    } finally {
      if (mine === attempt.current) {
        running.current = false;
        setPending(false);
      }
    }
  };

  return (
    <Radix.Root open={open} onOpenChange={change}>
      <Radix.Portal>
        <Radix.Overlay className={SCRIM} />
        <Radix.Content
          {...focus}
          {...props}
          className={cn(
            "fixed top-1/2 left-1/2 z-50 flex max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] max-w-100 -translate-x-1/2 -translate-y-1/2 flex-col gap-4 overflow-y-auto rounded-md border border-border bg-surface p-4 shadow-overlay",
            className,
          )}
        >
          <div className="flex flex-col gap-2">
            <Radix.Title className="text-base font-semibold break-words">
              {title}
            </Radix.Title>
            <Radix.Description asChild>
              <div className="break-words text-muted">{body}</div>
            </Radix.Description>
          </div>
          {error && (
            <div role="alert" className="rounded-sm bg-danger-soft p-2 text-danger">
              <p>{error.message}</p>
              {error.requestId && (
                <p className="font-mono text-xs break-all">
                  Request ID: {error.requestId}
                </p>
              )}
            </div>
          )}
          <div className="flex flex-wrap justify-end gap-2">
            <Radix.Cancel asChild>
              <Button aria-disabled={pending || undefined}>Cancel</Button>
            </Radix.Cancel>
            <Button variant="danger" loading={pending} onClick={confirm}>
              {confirmLabel}
            </Button>
          </div>
        </Radix.Content>
      </Radix.Portal>
    </Radix.Root>
  );
}
