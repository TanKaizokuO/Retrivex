// Signing and delivery of partner webhooks.
//
// Every event sent to a partner carries a signature header so that the receiver can tell
// it came from us and has not been replayed. The same verification routine is shipped to
// partners as a reference implementation.

import { createHmac, timingSafeEqual } from "node:crypto";

export const SIGNATURE_HEADER = "Pellwick-Signature";
export const TOLERANCE_SECONDS = 300;
export const REQUEST_TIMEOUT_MS = 10_000;

// Wait before retry number 1, 2, 3, 4 and 5.
export const RETRY_DELAYS_SECONDS = [60, 300, 1800, 7200, 43200] as const;

export const DEAD_LETTER_DAYS = 7;

export type EventType =
  | "parcel.deposited"
  | "parcel.collected"
  | "parcel.expired"
  | "parcel.returned"
  | "reservation.lapsed";

export interface WebhookEvent {
  id: string;
  type: EventType;
  occurred_at: string;
  parcel_ref: string;
  site_id: string;
}

export interface Endpoint {
  url: string;
  secret: string;
  // Set while a secret is being rotated, so that the receiver can switch at leisure.
  previousSecret?: string;
  disabled: boolean;
}

export type Outcome =
  | { kind: "delivered"; attempts: number }
  | { kind: "retry"; attempts: number; nextAt: Date }
  | { kind: "parked"; attempts: number; discardAfter: Date };

export type Transport = (
  url: string,
  headers: Record<string, string>,
  body: string,
  timeoutMs: number,
) => Promise<number>;

function digest(secret: string, timestamp: number, body: string): string {
  return createHmac("sha256", secret).update(`${timestamp}.${body}`).digest("hex");
}

export function signatureHeader(
  endpoint: Endpoint,
  body: string,
  timestamp: number,
): string {
  const parts = [`t=${timestamp}`, `v1=${digest(endpoint.secret, timestamp, body)}`];
  if (endpoint.previousSecret) {
    parts.push(`v1=${digest(endpoint.previousSecret, timestamp, body)}`);
  }
  return parts.join(",");
}

function sameHex(a: string, b: string): boolean {
  const left = Buffer.from(a, "hex");
  const right = Buffer.from(b, "hex");
  return left.length === right.length && timingSafeEqual(left, right);
}

export function verify(
  header: string,
  body: string,
  secret: string,
  nowSeconds: number,
): boolean {
  let timestamp: number | undefined;
  const candidates: string[] = [];

  for (const part of header.split(",")) {
    const [key, value] = part.split("=", 2);
    if (key === "t") timestamp = Number(value);
    if (key === "v1" && value) candidates.push(value);
  }

  if (timestamp === undefined || !Number.isFinite(timestamp)) return false;
  // Reject old messages, and also ones dated in the future by a badly set clock.
  if (Math.abs(nowSeconds - timestamp) > TOLERANCE_SECONDS) return false;

  const expected = digest(secret, timestamp, body);
  return candidates.some((candidate) => sameHex(candidate, expected));
}

// A 410 is the receiver saying the endpoint is gone for good. Retrying would only fill
// their logs, so we switch the endpoint off and leave a note for the partner team.
function isPermanentFailure(status: number): boolean {
  return status === 410;
}

export async function deliver(
  endpoint: Endpoint,
  event: WebhookEvent,
  attemptsSoFar: number,
  transport: Transport,
  now: Date = new Date(),
): Promise<Outcome> {
  const attempts = attemptsSoFar + 1;
  const parkedUntil = new Date(now.getTime() + DEAD_LETTER_DAYS * 86_400_000);

  if (endpoint.disabled) {
    return { kind: "parked", attempts: attemptsSoFar, discardAfter: parkedUntil };
  }

  // Serialise once: the bytes that are signed must be the bytes that are sent.
  const body = JSON.stringify(event);
  const timestamp = Math.floor(now.getTime() / 1000);
  const headers = {
    "Content-Type": "application/json",
    [SIGNATURE_HEADER]: signatureHeader(endpoint, body, timestamp),
    "Pellwick-Event-Id": event.id,
  };

  let status = 0;
  try {
    status = await transport(endpoint.url, headers, body, REQUEST_TIMEOUT_MS);
  } catch {
    // Timeouts and refused connections are ordinary failures and follow the schedule.
    status = 0;
  }

  if (status >= 200 && status < 300) {
    return { kind: "delivered", attempts };
  }

  if (isPermanentFailure(status)) {
    endpoint.disabled = true;
    return { kind: "parked", attempts, discardAfter: parkedUntil };
  }

  const delay = RETRY_DELAYS_SECONDS[attempts - 1];
  if (delay === undefined) {
    return { kind: "parked", attempts, discardAfter: parkedUntil };
  }
  return { kind: "retry", attempts, nextAt: new Date(now.getTime() + delay * 1000) };
}

// Receivers may see the same event more than once, for instance when their 200 reply is
// lost on the way back. They should remember event ids and ignore repeats.
export function makeDeduplicator(capacity = 10_000): (id: string) => boolean {
  const seen = new Set<string>();
  return (id: string): boolean => {
    if (seen.has(id)) return false;
    seen.add(id);
    if (seen.size > capacity) {
      const oldest = seen.values().next().value;
      if (oldest !== undefined) seen.delete(oldest);
    }
    return true;
  };
}
