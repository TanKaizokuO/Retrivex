import { LoaderCircle } from "lucide-react";
import Link from "next/link";
import type { ComponentProps, MouseEvent } from "react";

import { cn } from "@/lib/utils";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
export type ButtonSize = "md" | "sm";

interface Look {
  variant?: ButtonVariant;
  size?: ButtonSize;
}

const VARIANTS: Record<ButtonVariant, string> = {
  primary: "border-accent bg-accent text-accent-fg hover:opacity-90",
  secondary: "border-border-strong bg-surface text-fg hover:bg-sunken",
  ghost: "border-transparent text-fg hover:bg-sunken",
  danger: "border-danger bg-danger text-danger-fg hover:opacity-90",
};

const SIZES: Record<ButtonSize, string> = { md: "h-8 px-3", sm: "h-7 px-2" };

function look({ variant = "secondary", size = "md" }: Look, extra?: string) {
  return cn(
    "inline-flex cursor-pointer items-center justify-center gap-2 rounded-sm border text-13 font-medium whitespace-nowrap transition-colors",
    "disabled:cursor-not-allowed disabled:opacity-50 aria-disabled:cursor-progress aria-disabled:opacity-70",
    VARIANTS[variant],
    SIZES[size],
    extra,
  );
}

export type ButtonProps = ComponentProps<"button"> &
  Look & {
    /** Shows a spinner and ignores clicks; the button keeps the focus. */
    loading?: boolean;
  };

/** `type` is "button" unless said otherwise: pass `type="submit"` in a form. */
export function Button({
  variant,
  size,
  loading = false,
  className,
  children,
  onClick,
  type = "button",
  ...props
}: ButtonProps) {
  const click = (event: MouseEvent<HTMLButtonElement>) => {
    // Also stops a form being sent twice: Enter in a field clicks its submit button.
    if (loading) event.preventDefault();
    else onClick?.(event);
  };
  return (
    <button
      {...props}
      type={type}
      className={look({ variant, size }, className)}
      onClick={click}
      aria-disabled={loading || props["aria-disabled"]}
      aria-busy={loading || undefined}
    >
      {loading && (
        <LoaderCircle size={16} aria-hidden className="animate-spin" />
      )}
      {children}
    </button>
  );
}

/** A link that looks like a button. Never put a button inside a link. */
export function LinkButton({
  variant,
  size,
  className,
  ...props
}: ComponentProps<typeof Link> & Look) {
  return <Link {...props} className={look({ variant, size }, className)} />;
}
