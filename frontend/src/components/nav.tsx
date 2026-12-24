"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Suspense } from "react";

import { UserMenu } from "@/components/user-menu";
import { cn } from "@/lib/utils";

const LINKS = [
  { href: "/dashboard", label: "Dashboard" },
  { href: "/projects", label: "Projects" },
  { href: "/analyze", label: "Analyze" },
  { href: "/visualizer", label: "Visualizer" },
  { href: "/pipelines", label: "Pipelines" },
  { href: "/benchmarks", label: "Benchmarks" },
  { href: "/guide", label: "Guide" },
];

/** By whole segments: `/projects/1` is under `/projects`, `/projects-old` is not. */
export function isActive(pathname: string | null, href: string): boolean {
  return pathname === href || Boolean(pathname?.startsWith(`${href}/`));
}

function NavLinks({ pathname }: { pathname: string | null }) {
  return (
    <ul className="flex flex-wrap gap-1 max-md:-mx-2">
      {LINKS.map(({ href, label }) => {
        const active = isActive(pathname, href);
        return (
          <li key={href}>
            <Link
              href={href}
              aria-current={active ? "page" : undefined}
              className={cn(
                "inline-flex h-7 items-center rounded-sm px-2 text-13 font-medium",
                active
                  ? "bg-accent-soft text-accent"
                  : "text-muted hover:bg-sunken hover:text-fg",
              )}
            >
              {label}
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

function CurrentNavLinks() {
  return <NavLinks pathname={usePathname()} />;
}

export function Nav() {
  return (
    <header className="border-b border-border bg-surface">
      <div className="mx-auto flex w-full max-w-300 flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2">
        <Link href="/" className="rounded-sm text-base font-semibold">
          Retrivex
        </Link>
        {/* Below the brand on a narrow screen, beside it on a wide one. */}
        <nav aria-label="Main" className="order-last w-full md:order-none md:w-auto">
          {/* The path of a dynamic route is only known in the browser. */}
          <Suspense fallback={<NavLinks pathname={null} />}>
            <CurrentNavLinks />
          </Suspense>
        </nav>
        <div className="ml-auto flex min-w-0 items-center">
          <UserMenu />
        </div>
      </div>
    </header>
  );
}
