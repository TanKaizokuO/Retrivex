"use client";

import { Tabs as Radix } from "radix-ui";
import type { ComponentProps, ReactNode } from "react";

export interface TabItem {
  value: string;
  label: string;
  count?: number;
}

export type TabsProps = Omit<
  ComponentProps<typeof Radix.Root>,
  "value" | "onValueChange" | "children"
> & {
  value: string;
  onValueChange: (value: string) => void;
  items: TabItem[];
  /** The panel of the selected tab. */
  children: ReactNode;
};

export function Tabs({ items, children, value, ...props }: TabsProps) {
  return (
    <Radix.Root value={value} {...props}>
      <Radix.List className="flex flex-wrap gap-x-4 border-b border-border">
        {items.map((item) => (
          <Radix.Trigger
            key={item.value}
            value={item.value}
            className="-mb-px inline-flex h-8 cursor-pointer items-center gap-2 border-b-2 border-transparent text-13 font-medium text-muted hover:text-fg data-[state=active]:border-accent data-[state=active]:text-fg"
          >
            {item.label}
            {item.count !== undefined && (
              <span className="rounded-sm bg-sunken px-1 font-mono text-xs text-muted tabular-nums">
                {item.count}
              </span>
            )}
          </Radix.Trigger>
        ))}
      </Radix.List>
      <Radix.Content value={value} className="pt-4">
        {children}
      </Radix.Content>
    </Radix.Root>
  );
}
