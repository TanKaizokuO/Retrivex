import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

/** A placeholder block: give it the size of what is loading, such as `h-4 w-40`. */
export function Skeleton({ className, ...props }: ComponentProps<"div">) {
  return (
    <div
      aria-hidden
      {...props}
      className={cn("animate-pulse rounded-sm bg-border", className)}
    />
  );
}
