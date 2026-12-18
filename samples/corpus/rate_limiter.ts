/**
 * A sliding-window rate limiter for the Acme dashboard client.
 *
 * The limiter remembers the time of every accepted call inside the window. A call is allowed only
 * when fewer than `limit` calls were accepted during the last `windowMs` milliseconds.
 */

export interface RateLimiterOptions {
  /** Number of calls allowed inside one window. */
  limit: number;
  /** Window length in milliseconds. */
  windowMs: number;
  /** Clock used for testing; defaults to Date.now. */
  now?: () => number;
}

export class RateLimiter {
  private readonly limit: number;
  private readonly windowMs: number;
  private readonly now: () => number;
  private readonly hits: number[] = [];

  constructor(options: RateLimiterOptions) {
    if (options.limit < 1) {
      throw new RangeError("limit must be at least 1");
    }
    this.limit = options.limit;
    this.windowMs = options.windowMs;
    this.now = options.now ?? Date.now;
  }

  /** Returns true and records the call when it fits in the window, otherwise returns false. */
  tryAcquire(): boolean {
    const current = this.now();
    this.evict(current);
    if (this.hits.length >= this.limit) {
      return false;
    }
    this.hits.push(current);
    return true;
  }

  /** Milliseconds until the next call would be accepted; zero when one is accepted now. */
  retryAfterMs(): number {
    const current = this.now();
    this.evict(current);
    if (this.hits.length < this.limit) {
      return 0;
    }
    return this.hits[0] + this.windowMs - current;
  }

  private evict(current: number): void {
    const cutoff = current - this.windowMs;
    while (this.hits.length > 0 && this.hits[0] <= cutoff) {
      this.hits.shift();
    }
  }
}

export function createDashboardLimiter(): RateLimiter {
  return new RateLimiter({ limit: 30, windowMs: 60_000 });
}
