"use client";

import {
  createContext,
  isValidElement,
  useContext,
  useId,
  type ComponentProps,
  type ReactNode,
} from "react";

import { cn } from "@/lib/utils";

interface FieldState {
  id: string;
  describedBy?: string;
  invalid: boolean;
  required: boolean;
}

const FieldContext = createContext<FieldState | null>(null);

interface ControlProps {
  id?: string;
  required?: boolean;
  "aria-describedby"?: string;
  "aria-invalid"?: ComponentProps<"input">["aria-invalid"];
}

/** The id and ARIA attributes a control inside a `Field` needs. Its own props win. */
export function useFieldControl<P extends ControlProps>(props: P): P {
  const field = useContext(FieldContext);
  if (!field) return props;
  return {
    ...props,
    id: props.id ?? field.id,
    required: props.required ?? (field.required || undefined),
    "aria-invalid": props["aria-invalid"] ?? (field.invalid || undefined),
    "aria-describedby":
      cn(props["aria-describedby"], field.describedBy) || undefined,
  };
}

export type FieldProps = Omit<ComponentProps<"div">, "children"> & {
  label: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  required?: boolean;
  children: ReactNode;
};

/** A label, a control, a hint and an error, wired together. */
export function Field({
  label,
  hint,
  error,
  required = false,
  className,
  children,
  ...props
}: FieldProps) {
  const generated = useId();
  const child = isValidElement<ControlProps>(children) ? children : null;
  const id = child?.props.id ?? generated;
  const hintId = `${generated}-hint`;
  const errorId = `${generated}-error`;
  const invalid = Boolean(error);
  const describedBy = cn(Boolean(hint) && hintId, invalid && errorId);
  // A checkbox or a switch sits before its label, on one line.
  const inline = child?.type === Checkbox || child?.type === Switch;
  const caption = (
    <label htmlFor={id} className="text-xs font-medium">
      {label}
      {required && (
        <span aria-hidden className="text-muted">
          {" *"}
        </span>
      )}
    </label>
  );
  return (
    <FieldContext.Provider
      value={{ id, describedBy: describedBy || undefined, invalid, required }}
    >
      <div {...props} className={cn("flex min-w-0 flex-col gap-1", className)}>
        {inline ? (
          <div className="flex items-center gap-2">
            {children}
            {caption}
          </div>
        ) : (
          <>
            {caption}
            {children}
          </>
        )}
        {hint ? (
          <p id={hintId} className="text-xs text-muted">
            {hint}
          </p>
        ) : null}
        {/* Always there, so a screen reader hears an error that appears. */}
        <p
          id={errorId}
          aria-live="polite"
          className="text-xs text-danger empty:-mt-1"
        >
          {error}
        </p>
      </div>
    </FieldContext.Provider>
  );
}

const CONTROL =
  "min-w-0 rounded-sm border border-border-strong bg-surface px-2 text-13 text-fg disabled:cursor-not-allowed disabled:opacity-50 aria-invalid:border-danger";

export function Input({ className, ...props }: ComponentProps<"input">) {
  return (
    <input {...useFieldControl(props)} className={cn(CONTROL, "h-8", className)} />
  );
}

export function Textarea({ className, ...props }: ComponentProps<"textarea">) {
  return (
    <textarea
      {...useFieldControl(props)}
      className={cn(CONTROL, "min-h-20 py-1.5", className)}
    />
  );
}

export function Select({ className, ...props }: ComponentProps<"select">) {
  return (
    <select
      {...useFieldControl(props)}
      className={cn(CONTROL, "h-8", className)}
    />
  );
}

export function Checkbox({
  className,
  ...props
}: Omit<ComponentProps<"input">, "type">) {
  return (
    <input
      {...useFieldControl(props)}
      type="checkbox"
      className={cn(
        "m-1 size-4 shrink-0 cursor-pointer accent-accent disabled:cursor-not-allowed",
        className,
      )}
    />
  );
}

/** A checkbox with `role="switch"`. `className` goes on the wrapper. */
export function Switch({
  className,
  ...props
}: Omit<ComponentProps<"input">, "type" | "role">) {
  return (
    <span
      className={cn("relative inline-flex h-6 w-10 shrink-0 items-center", className)}
    >
      <input
        {...useFieldControl(props)}
        type="checkbox"
        role="switch"
        className="peer absolute inset-0 z-10 m-0 cursor-pointer opacity-0 disabled:cursor-not-allowed"
      />
      <span
        aria-hidden
        className="mx-auto h-5 w-9 rounded-full border border-border-strong bg-sunken peer-checked:border-accent peer-checked:bg-accent peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-accent peer-disabled:opacity-50"
      />
      <span
        aria-hidden
        className="pointer-events-none absolute left-1.5 size-3 rounded-full bg-border-strong transition-transform peer-checked:translate-x-4 peer-checked:bg-accent-fg"
      />
    </span>
  );
}
