import { ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";
import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

/**
 * A real `<table>` that scrolls inside its own box. Put `<thead>`, `<tbody>`, `<tr>`, `Th` and
 * `Td` in it, and name it with a `<caption className="sr-only">` or `aria-label`. A selected row
 * is `<tr aria-selected="true">`.
 */
export function Table({ className, ...props }: ComponentProps<"table">) {
  return (
    <div className="max-w-full overflow-x-auto rounded-md border border-border bg-surface">
      <table
        {...props}
        className={cn(
          "w-full border-collapse text-13 [&_tbody_tr]:border-t [&_tbody_tr]:border-border [&_thead]:bg-sunken [&_tr[aria-selected=true]]:bg-accent-soft",
          className,
        )}
      />
    </div>
  );
}

export type Sort = "ascending" | "descending" | "none";

const SORT_ICONS = {
  ascending: ArrowUp,
  descending: ArrowDown,
  none: ArrowUpDown,
};

/**
 * A column head, aligned like its cells: left, or right with `numeric`. With `onSort` it is a
 * button; `sort` is the column's current order.
 */
export function Th({
  sort,
  onSort,
  numeric = false,
  className,
  children,
  ...props
}: ComponentProps<"th"> & {
  sort?: Sort;
  onSort?: () => void;
  numeric?: boolean;
}) {
  const order = sort ?? (onSort ? "none" : undefined);
  const Icon = SORT_ICONS[order ?? "none"];
  return (
    <th
      scope="col"
      aria-sort={order}
      {...props}
      className={cn(
        "h-8 px-3 text-xs font-medium text-muted",
        numeric ? "text-right" : "text-left",
        className,
      )}
    >
      {onSort ? (
        <button
          type="button"
          onClick={onSort}
          className="inline-flex min-h-6 cursor-pointer items-center gap-1 rounded-sm hover:text-fg"
        >
          {children}
          <Icon size={16} aria-hidden />
        </button>
      ) : (
        children
      )}
    </th>
  );
}

/** A cell. `numeric` sets it right-aligned in the mono font. Give its `Th` `numeric` too. */
export function Td({
  numeric,
  className,
  ...props
}: ComponentProps<"td"> & { numeric?: boolean }) {
  return (
    <td
      {...props}
      className={cn(
        "h-8 px-3 py-1.5",
        numeric && "text-right font-mono whitespace-nowrap tabular-nums",
        className,
      )}
    />
  );
}
