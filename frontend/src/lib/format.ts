/** Numbers and times as the UI shows them. A missing value says so; it is never shown as zero. */

const MISSING = "Not available";

type Value = number | null | undefined;

function known(value: Value): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

const oneDecimal = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });

/** 1024-based: "512 B", "1.5 KB", "12 MB". A missing size is "--". */
export function formatBytes(bytes: Value): string {
  if (!known(bytes)) return "--";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = bytes;
  let unit = 0;
  // 1023.95 would round to "1,024", which belongs in the next unit.
  while (Math.abs(size) >= 1023.95 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${oneDecimal.format(size)} ${units[unit]}`;
}

/** "999", "1.2k", "3.4M". */
export function formatCount(count: Value): string {
  if (!known(count)) return MISSING;
  const units = ["", "k", "M", "B"];
  let size = count;
  let unit = 0;
  while (Math.abs(size) >= 999.95 && unit < units.length - 1) {
    size /= 1000;
    unit += 1;
  }
  return `${oneDecimal.format(size)}${units[unit]}`;
}

const relative = new Intl.RelativeTimeFormat("en", { numeric: "always" });

const STEPS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["year", 365 * 86400],
  ["month", 30 * 86400],
  ["day", 86400],
  ["hour", 3600],
  ["minute", 60],
];

/**
 * "3 hours ago", "in 2 days", "just now". `now` is passed in, because the clock must not be read
 * while a page is prerendered.
 */
export function formatRelative(
  iso: string | null | undefined,
  now: Date | number,
): string {
  const then = iso ? Date.parse(iso) : Number.NaN;
  if (Number.isNaN(then)) return MISSING;
  const seconds = (then - Number(now)) / 1000;
  for (const [unit, size] of STEPS) {
    if (Math.abs(seconds) >= size) {
      return relative.format(Math.trunc(seconds / size), unit);
    }
  }
  return "just now";
}

/** A share from 0 to 1: 0.853 is "85.3%". */
export function formatPercent(ratio: Value): string {
  if (!known(ratio)) return MISSING;
  return `${oneDecimal.format(ratio * 100)}%`;
}

/** "340 ms", "1.2 s", "2 min 5 s". */
export function formatMs(ms: Value): string {
  if (!known(ms)) return MISSING;
  if (ms < 999.5) return `${oneDecimal.format(ms)} ms`;
  if (ms < 59_950) return `${oneDecimal.format(ms / 1000)} s`;
  const seconds = Math.round(ms / 1000);
  return `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

const dollars = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
});
const fractions = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumSignificantDigits: 2,
});

/** US dollars; under a cent keeps two significant digits ("$0.00012"). */
export function formatUsd(amount: Value): string {
  if (!known(amount)) return MISSING;
  const small = amount !== 0 && Math.abs(amount) < 0.01;
  return (small ? fractions : dollars).format(amount);
}

const calendarDay = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
});

/** "just now", "3 hours ago", up to 7 days; after that the date ("12 Dec 2026"). */
export function formatRecent(
  iso: string | null | undefined,
  now: Date | number,
): string {
  const then = iso ? Date.parse(iso) : Number.NaN;
  if (Number.isNaN(then)) return MISSING;
  // A server clock slightly ahead of the browser's must not read "in 2 seconds".
  const age = Math.max(0, Number(now) - then);
  return age < 8 * 86_400_000
    ? formatRelative(iso, then + age)
    : calendarDay.format(then);
}
