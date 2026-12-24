"use client";

import { useId, type ComponentProps, type ReactNode } from "react";

import { cn } from "@/lib/utils";

export type CardProps = Omit<ComponentProps<"section">, "title"> & {
  title?: ReactNode;
  actions?: ReactNode;
};

export function Card({
  title,
  actions,
  className,
  children,
  ...props
}: CardProps) {
  const titleId = useId();
  return (
    <section
      aria-labelledby={title ? titleId : undefined}
      {...props}
      className={cn(
        "min-w-0 rounded-md border border-border bg-surface p-4",
        className,
      )}
    >
      {(title || actions) && (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          {title ? (
            <h2 id={titleId} className="text-base font-semibold break-words">
              {title}
            </h2>
          ) : null}
          {actions ? (
            <div className="ml-auto flex flex-wrap gap-2">{actions}</div>
          ) : null}
        </div>
      )}
      {children}
    </section>
  );
}
