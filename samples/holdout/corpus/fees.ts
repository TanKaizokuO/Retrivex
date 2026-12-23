// Overstay fees and return dates.
//
// All money is held in euro cents. All times are milliseconds since the epoch so that
// daylight saving changes cannot add or remove an hour from anybody's free period.

export type Size = "S" | "M" | "L" | "XL";

export const HOUR_MS = 3_600_000;
export const DAY_MS = 24 * HOUR_MS;

export const FREE_HOURS_STANDARD = 72;
export const FREE_HOURS_PLUS = 120;
export const RETURN_AFTER_HOURS = 168;

export const DAILY_FEE_CENTS: Record<Size, number> = {
  S: 150,
  M: 150,
  L: 250,
  XL: 250,
};

export const FEE_CAP_CENTS = 800;

// A day is waived when the bank could not be used for longer than this during it.
export const OUTAGE_WAIVER_MINUTES = 120;

export interface Outage {
  startMs: number;
  endMs: number;
}

export interface Parcel {
  size: Size;
  depositedAtMs: number;
  // When the SMS or e-mail with the code was confirmed as delivered, if it ever was.
  notifiedAtMs?: number;
  plusMember: boolean;
}

export interface FeeLine {
  day: number;
  fromMs: number;
  cents: number;
  waived: boolean;
  reason?: "outage" | "cap";
}

export interface Statement {
  freeUntilMs: number;
  returnAtMs: number;
  lines: FeeLine[];
  totalCents: number;
}

// The clock starts when the recipient could first have known about the parcel. A code
// that arrives late must not eat into the free period.
export function clockStart(parcel: Parcel): number {
  return Math.max(parcel.depositedAtMs, parcel.notifiedAtMs ?? parcel.depositedAtMs);
}

export function freeUntil(parcel: Parcel): number {
  const hours = parcel.plusMember ? FREE_HOURS_PLUS : FREE_HOURS_STANDARD;
  return clockStart(parcel) + hours * HOUR_MS;
}

export function returnAt(parcel: Parcel): number {
  return clockStart(parcel) + RETURN_AFTER_HOURS * HOUR_MS;
}

function outageMinutes(outages: Outage[], fromMs: number, toMs: number): number {
  let total = 0;
  for (const outage of outages) {
    const overlap = Math.min(outage.endMs, toMs) - Math.max(outage.startMs, fromMs);
    if (overlap > 0) total += overlap;
  }
  return total / 60_000;
}

// Build the list of chargeable days up to the moment of collection. A day that has been
// started is charged in full; there are no hourly rates.
export function statement(
  parcel: Parcel,
  collectedAtMs: number,
  outages: Outage[] = [],
): Statement {
  const freeEnd = freeUntil(parcel);
  const due = returnAt(parcel);
  const end = Math.min(collectedAtMs, due);
  const lines: FeeLine[] = [];
  let total = 0;

  for (let day = 0, from = freeEnd; from < end; day += 1, from = freeEnd + day * DAY_MS) {
    const rate = DAILY_FEE_CENTS[parcel.size];
    const to = Math.min(from + DAY_MS, due);

    if (outageMinutes(outages, from, to) > OUTAGE_WAIVER_MINUTES) {
      lines.push({ day: day + 1, fromMs: from, cents: 0, waived: true, reason: "outage" });
      continue;
    }

    const charge = Math.min(rate, FEE_CAP_CENTS - total);
    total += charge;
    lines.push({
      day: day + 1,
      fromMs: from,
      cents: charge,
      waived: charge === 0,
      reason: charge < rate ? "cap" : undefined,
    });
  }

  return { freeUntilMs: freeEnd, returnAtMs: due, lines, totalCents: total };
}

export function formatEuros(cents: number): string {
  const whole = Math.floor(cents / 100);
  const part = String(cents % 100).padStart(2, "0");
  return `EUR ${whole}.${part}`;
}

export function isDueForReturn(parcel: Parcel, nowMs: number): boolean {
  return nowMs >= returnAt(parcel);
}

// One line for the bank screen, shown before the payment prompt.
export function screenSummary(result: Statement): string {
  if (result.totalCents === 0) return "Nothing to pay. Enter your code to collect.";
  const charged = result.lines.filter((line) => line.cents > 0).length;
  const unit = charged === 1 ? "day" : "days";
  return `${formatEuros(result.totalCents)} to pay for ${charged} extra ${unit}.`;
}

export interface Receipt {
  parcelRef: string;
  paidCents: number;
  paidAtMs: number;
  terminalToken: string;
}

// A parcel can have more than one receipt against it, for example when another overstay
// day began after an earlier payment. Only the part not yet covered is asked for.
export function outstanding(result: Statement, receipts: Receipt[]): number {
  const paid = receipts.reduce((sum, receipt) => sum + receipt.paidCents, 0);
  return Math.max(0, result.totalCents - paid);
}

// Support agents refund through the billing service, never through the terminal. A
// refund can never be larger than what was actually taken for this parcel.
export function refundable(receipts: Receipt[], requestedCents: number): number {
  const paid = receipts.reduce((sum, receipt) => sum + receipt.paidCents, 0);
  return Math.max(0, Math.min(paid, requestedCents));
}

// Used by the reminder job: true during the last day of the free period, so that exactly
// one message goes out before anything becomes chargeable.
export function reminderDue(parcel: Parcel, nowMs: number): boolean {
  const end = freeUntil(parcel);
  return nowMs >= end - DAY_MS && nowMs < end;
}
