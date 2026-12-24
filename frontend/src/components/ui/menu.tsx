"use client";

import { DropdownMenu } from "radix-ui";
import { useRef, useState, type ComponentProps, type ReactElement } from "react";

import { useCloseOnHide } from "@/components/ui/overlay";
import { cn } from "@/lib/utils";

export interface MenuItem {
  label: string;
  onSelect: () => void;
  danger?: boolean;
  disabled?: boolean;
}

export const MENU_CONTENT =
  "z-50 min-w-40 max-w-[calc(100vw-1rem)] rounded-md border border-border bg-surface p-1 text-13 text-fg shadow-overlay";
export const MENU_ITEM =
  "flex min-h-7 cursor-pointer items-center gap-2 rounded-sm px-2 select-none data-disabled:cursor-not-allowed data-disabled:opacity-50 data-highlighted:bg-sunken";

export type MenuProps = Omit<
  ComponentProps<typeof DropdownMenu.Content>,
  "children"
> & {
  /** One element that takes a ref and button props, such as a `Button`. */
  trigger: ReactElement;
  items: MenuItem[];
};

export function Menu({ trigger, items, className, ...props }: MenuProps) {
  const [open, setOpen] = useState(false);
  const chosen = useRef<(() => void) | null>(null);
  useCloseOnHide(open, () => setOpen(false));
  // Run the choice once the menu is gone and the focus is back on the trigger, so that a dialog
  // it opens returns the focus there.
  const closed = () => {
    const action = chosen.current;
    chosen.current = null;
    if (action) setTimeout(action, 0);
  };
  return (
    <DropdownMenu.Root open={open} onOpenChange={setOpen}>
      <DropdownMenu.Trigger asChild>{trigger}</DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content
          align="end"
          sideOffset={4}
          {...props}
          onCloseAutoFocus={closed}
          className={cn(MENU_CONTENT, className)}
        >
          {items.map((item) => (
            <DropdownMenu.Item
              key={item.label}
              disabled={item.disabled}
              onSelect={() => {
                chosen.current = item.onSelect;
              }}
              className={cn(MENU_ITEM, item.danger && "text-danger")}
            >
              {item.label}
            </DropdownMenu.Item>
          ))}
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}
