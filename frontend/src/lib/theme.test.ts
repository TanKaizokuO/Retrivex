import { afterEach, describe, expect, it } from "vitest";

import { setTheme, storedTheme, THEME_SCRIPT } from "./theme";

const attribute = () => document.documentElement.getAttribute("data-theme");

afterEach(() => {
  setTheme("system");
});

describe("theme", () => {
  it("forces a chosen theme and follows the system otherwise", () => {
    setTheme("dark");
    expect([attribute(), storedTheme()]).toEqual(["dark", "dark"]);
    setTheme("system");
    expect([attribute(), storedTheme()]).toEqual([null, "system"]);
  });

  it("applies the stored choice from the script in the head", () => {
    const run = () => new Function(THEME_SCRIPT)();
    setTheme("light");
    document.documentElement.removeAttribute("data-theme");
    run();
    expect(attribute()).toBe("light");
    document.documentElement.removeAttribute("data-theme");
    window.localStorage.setItem("retrivex-theme", "anything");
    run();
    expect(attribute()).toBeNull();
  });
});
