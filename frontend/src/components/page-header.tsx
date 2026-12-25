import type { ComponentProps, ReactNode, Ref } from "react";

import { cn } from "@/lib/utils";

export type PageHeaderProps = Omit<ComponentProps<"header">, "title"> & {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  /** To move the focus to the heading. */
  titleRef?: Ref<HTMLHeadingElement>;
};

/** The page's one `h1`, 32 px below the navigation. */
export function PageHeader({
  title,
  description,
  actions,
  titleRef,
  className,
  ...props
}: PageHeaderProps) {
  return (
    <header
      {...props}
      className={cn(
        "flex flex-wrap items-start justify-between gap-3 pt-8 pb-6",
        className,
      )}
    >
      <div className="min-w-0">
        <h1
          ref={titleRef}
          tabIndex={titleRef ? -1 : undefined}
          className="text-xl font-semibold break-words"
        >
          {title}
        </h1>
        {description ? (
          <p className="max-w-prose text-muted">{description}</p>
        ) : null}
      </div>
      {actions ? <div className="flex flex-wrap gap-2">{actions}</div> : null}
    </header>
  );
}
