"use client";

import type { ComponentProps, ReactNode } from "react";

import { Button, LinkButton } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { toApiError } from "@/lib/api/errors";
import { retryHelps, waitNote } from "@/lib/refusal";
import { cn } from "@/lib/utils";

/*
 * Empty, error and not found look different on purpose: a dashed box, a red block, a page title.
 */

type DivProps = Omit<ComponentProps<"div">, "title">;

/**
 * First load. Say what is loading ("Loading projects"). Where the shape of the content is known,
 * build it from `Skeleton` instead.
 */
export function LoadingState({
  label,
  className,
  ...props
}: DivProps & { label: string }) {
  return (
    <div
      role="status"
      {...props}
      className={cn("flex flex-col gap-2 py-2", className)}
    >
      <span className="sr-only">{label}</span>
      <Skeleton className="h-4 w-1/3" />
      <Skeleton className="h-4 w-full" />
      <Skeleton className="h-4 w-2/3" />
    </div>
  );
}

export function EmptyState({
  title,
  body,
  action,
  className,
  ...props
}: DivProps & { title: string; body?: ReactNode; action?: ReactNode }) {
  return (
    <div
      {...props}
      className={cn(
        "flex flex-col items-center gap-2 rounded-md border border-dashed border-border-strong p-6 text-center",
        className,
      )}
    >
      <h2 className="text-base font-semibold">{title}</h2>
      {body ? <div className="max-w-prose text-muted">{body}</div> : null}
      {action ? <div className="mt-2">{action}</div> : null}
    </div>
  );
}

/** A failed load, shown where the data would be, with the server's message. */
export function ErrorState({
  error,
  onRetry,
  className,
  ...props
}: DivProps & { error: unknown; onRetry?: () => void }) {
  const failure = toApiError(error);
  return (
    <div
      role="alert"
      {...props}
      className={cn(
        "flex flex-col items-start gap-2 rounded-md border border-danger bg-danger-soft p-4",
        className,
      )}
    >
      <p className="font-medium break-words text-danger">{failure.message}</p>
      {waitNote(failure) && <p className="text-danger">{waitNote(failure)}</p>}
      {failure.requestId && (
        <p className="font-mono text-xs break-all text-fg">
          Request ID: {failure.requestId}
        </p>
      )}
      {onRetry && retryHelps(failure) && (
        <Button size="sm" onClick={onRetry}>
          Retry
        </Button>
      )}
    </div>
  );
}

/** Something that is not there, or is someone else's. Stands for the whole page. */
export function NotFoundState({
  what,
  href,
  linkLabel,
  className,
  ...props
}: DivProps & { what: string; href: string; linkLabel: string }) {
  return (
    <div {...props} className={cn("flex flex-col items-start gap-3", className)}>
      <h1 className="text-xl font-semibold break-words">{what} not found</h1>
      <p className="text-muted">
        It does not exist, or your account cannot see it.
      </p>
      <LinkButton href={href}>{linkLabel}</LinkButton>
    </div>
  );
}
