import { render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Providers } from "@/app/providers";

const pageshow = (persisted: boolean) =>
  window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted }));

afterEach(() => vi.unstubAllGlobals());

describe("Providers", () => {
  it("loads a page again when the browser brings it back whole", () => {
    const reload = vi.fn();
    vi.stubGlobal("location", { origin: window.location.origin, reload });
    const view = render(<Providers>content</Providers>);
    pageshow(false);
    expect(reload).not.toHaveBeenCalled();
    pageshow(true);
    expect(reload).toHaveBeenCalledOnce();
    view.unmount();
    pageshow(true);
    expect(reload).toHaveBeenCalledOnce();
  });
});
