import { describe, expect, it } from "vitest";

import {
  formatBytes,
  formatCount,
  formatMs,
  formatPercent,
  formatRecent,
  formatRelative,
  formatUsd,
} from "./format";

describe("format", () => {
  it("says a missing value is missing, never zero", () => {
    for (const missing of [null, undefined, Number.NaN]) {
      expect(formatBytes(missing)).toBe("--");
      expect(formatCount(missing)).toBe("Not available");
      expect(formatPercent(missing)).toBe("Not available");
      expect(formatMs(missing)).toBe("Not available");
      expect(formatUsd(missing)).toBe("Not available");
    }
    expect(formatRelative(null, 0)).toBe("Not available");
    expect(formatRelative("not a date", 0)).toBe("Not available");
  });

  it("scales bytes and counts, rolling over at the unit", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(12 * 1024 * 1024)).toBe("12 MB");
    expect(formatBytes(1024 * 1024 - 1)).toBe("1 MB");
    expect(formatCount(999)).toBe("999");
    expect(formatCount(1234)).toBe("1.2k");
    expect(formatCount(999_999)).toBe("1M");
  });

  it("formats times, shares and money", () => {
    const now = Date.parse("2026-03-10T12:00:00Z");
    expect(formatRelative("2026-03-10T11:59:30Z", now)).toBe("just now");
    expect(formatRelative("2026-03-10T09:00:00Z", now)).toBe("3 hours ago");
    expect(formatRelative("2026-03-12T12:00:00Z", now)).toBe("in 2 days");
    expect(formatPercent(0.853)).toBe("85.3%");
    expect(formatMs(340)).toBe("340 ms");
    expect(formatMs(1234)).toBe("1.2 s");
    expect(formatMs(125_000)).toBe("2 min 5 s");
    expect(formatUsd(0)).toBe("$0.00");
    expect(formatUsd(12.3)).toBe("$12.30");
    expect(formatUsd(0.00012)).toBe("$0.00012");
  });
});

describe("formatRecent", () => {
  const now = Date.parse("2026-12-20T12:00:00Z");
  const ago = (seconds: number) =>
    formatRecent(new Date(now - seconds * 1000).toISOString(), now);

  it("counts up to a week and then gives the date", () => {
    expect(ago(30)).toBe("just now");
    expect(ago(-30)).toBe("just now");
    expect(ago(5 * 60)).toBe("5 minutes ago");
    expect(ago(3 * 3600)).toBe("3 hours ago");
    expect(ago(7 * 86400)).toBe("7 days ago");
    expect(ago(8 * 86400)).toBe("12 Dec 2026");
    expect(formatRecent(null, now)).toBe("Not available");
  });
});
