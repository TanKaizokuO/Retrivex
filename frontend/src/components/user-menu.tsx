"use client";

import { useQueryClient } from "@tanstack/react-query";
import { Check, CircleUser, SunMoon } from "lucide-react";
import { DropdownMenu } from "radix-ui";
import { useState, useSyncExternalStore } from "react";

import { Button, LinkButton } from "@/components/ui/button";
import { MENU_CONTENT, MENU_ITEM } from "@/components/ui/menu";
import { useCloseOnHide } from "@/components/ui/overlay";
import { $api } from "@/lib/api/client";
import { isSignedOut } from "@/lib/session";
import { setTheme, storedTheme, subscribeTheme, type Theme } from "@/lib/theme";

const THEMES: { value: Theme; label: string }[] = [
  { value: "system", label: "System" },
  { value: "light", label: "Light" },
  { value: "dark", label: "Dark" },
];

function ThemeItems() {
  const theme = useSyncExternalStore(
    subscribeTheme,
    storedTheme,
    () => "system" as const,
  );
  return (
    <DropdownMenu.RadioGroup
      value={theme}
      onValueChange={(value) => setTheme(value as Theme)}
    >
      <DropdownMenu.Label className="px-2 py-1 text-xs text-muted">
        Theme
      </DropdownMenu.Label>
      {THEMES.map(({ value, label }) => (
        <DropdownMenu.RadioItem key={value} value={value} className={MENU_ITEM}>
          <span className="inline-flex w-4">
            <DropdownMenu.ItemIndicator>
              <Check size={16} aria-hidden />
            </DropdownMenu.ItemIndicator>
          </span>
          {label}
        </DropdownMenu.RadioItem>
      ))}
    </DropdownMenu.RadioGroup>
  );
}

/** Who is signed in, the theme, and signing out. */
export function UserMenu() {
  const [open, setOpen] = useState(false);
  useCloseOnHide(open, () => setOpen(false));
  // A 401 here only means "not signed in": no redirect.
  const me = $api.useQuery(
    "get",
    "/api/v1/auth/me",
    {},
    { meta: { anonymous: true } },
  );
  const client = useQueryClient();
  const logout = $api.useMutation("post", "/api/v1/auth/logout", {
    onSuccess: () => {
      // Nothing of this account may stay in a page the browser keeps for the Back button.
      client.clear();
      // A full load on purpose: the next page starts with no hidden pages.
      // eslint-disable-next-line @next/next/no-location-assign-relative-destination
      window.location.assign("/");
    },
  });
  const user = isSignedOut(me.error) ? undefined : me.data;
  return (
    <div className="flex min-h-8 items-center gap-2">
      {!user && !me.isPending && (
        <LinkButton href="/login" size="sm">
          Sign in
        </LinkButton>
      )}
      <DropdownMenu.Root open={open} onOpenChange={setOpen}>
        <DropdownMenu.Trigger asChild>
          {user ? (
            <Button variant="ghost" size="sm" aria-label={`Account: ${user.email}`}>
              <CircleUser size={16} aria-hidden />
              <span className="max-w-40 truncate max-sm:hidden">
                {user.email}
              </span>
            </Button>
          ) : (
            <Button variant="ghost" size="sm" aria-label="Theme">
              <SunMoon size={16} aria-hidden />
            </Button>
          )}
        </DropdownMenu.Trigger>
        <DropdownMenu.Portal>
          <DropdownMenu.Content
            align="end"
            sideOffset={4}
            className={MENU_CONTENT}
          >
            {user && (
              <>
                <DropdownMenu.Label className="px-2 py-1 text-xs break-all text-muted">
                  Signed in as {user.email}
                </DropdownMenu.Label>
                <DropdownMenu.Separator className="my-1 h-px bg-border" />
              </>
            )}
            <ThemeItems />
            {user && (
              <>
                <DropdownMenu.Separator className="my-1 h-px bg-border" />
                <DropdownMenu.Item
                  className={MENU_ITEM}
                  onSelect={() => logout.mutate({})}
                >
                  Sign out
                </DropdownMenu.Item>
              </>
            )}
          </DropdownMenu.Content>
        </DropdownMenu.Portal>
      </DropdownMenu.Root>
    </div>
  );
}
