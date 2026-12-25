// covers: F-UI-01, F-UI-03
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { toast } from "sonner";
import { describe, expect, it, vi } from "vitest";

import PageError from "@/app/error";
import NotFound from "@/app/not-found";
import { Providers } from "@/app/providers";
import { ApiError } from "@/lib/api/errors";

describe("application shell", () => {
  it("mounts one toast host that shows messages from any page", async () => {
    render(<Providers>page</Providers>);
    act(() => {
      toast.error("The upload failed");
    });
    expect(await screen.findByText("The upload failed")).toBeInTheDocument();
    expect(
      screen.getAllByRole("region", { name: /Notifications/ }),
    ).toHaveLength(1);
  });

  it("shows a page that threw, with the reason and a retry", async () => {
    const retry = vi.fn();
    render(
      <PageError
        error={
          new ApiError({
            status: 500,
            code: "INTERNAL_ERROR",
            message: "It broke",
          })
        }
        retry={retry}
      />,
    );
    expect(
      screen.getByRole("heading", { name: "This page failed to load" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("It broke");
    await userEvent.setup().click(screen.getByRole("button", { name: "Retry" }));
    expect(retry).toHaveBeenCalledOnce();
  });

  it("names the page its not-found button links to", () => {
    render(<NotFound />);
    expect(
      screen.getByRole("heading", { name: "Page not found" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Go to the home page" }),
    ).toHaveAttribute("href", "/");
  });
});
