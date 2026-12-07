import type {
  Compounding,
  InterestAdjustmentMode,
  LoanStatus,
  OddDaysMethod,
  PaymentFrequency,
  RateChangePolicy,
} from "../api/loans";

// Display labels and formats shared by the Loans tab's components.

export const STATUS_LABELS: Record<LoanStatus, string> = { active: "Active", matured: "Matured", paid_out: "Paid out" };
export const COMPOUNDING_LABELS: Record<Compounding, string> = {
  monthly: "Monthly",
  semi_annual: "Semi-annual",
  annual: "Annual",
};
export const ODD_DAYS_LABELS: Record<OddDaysMethod, string> = {
  simple: "Simple",
  compound: "Compound",
};
export const FREQUENCY_LABELS: Record<PaymentFrequency, string> = {
  monthly: "Monthly",
  semi_monthly: "Semi-monthly",
  fortnightly: "Fortnightly",
  weekly: "Weekly",
  accelerated_fortnightly: "Accelerated fortnightly",
  accelerated_weekly: "Accelerated weekly",
};
export const ADJUSTMENT_MODE_LABELS: Record<InterestAdjustmentMode, string> = {
  separate: "Paid separately",
  deducted_from_advance: "Deducted from the advance",
};
export const POLICY_LABELS: Record<RateChangePolicy, string> = {
  held: "Payment held",
  recalculated: "Payment recalculated",
};

const DECIMAL = /^(-?)(\d+)(?:\.(\d{1,2}))?$/;

/**
 * A money amount from the server's decimal string, with thousands separators and two decimals,
 * worked on the digits so no float rounding creeps in. A dash for nothing; anything that isn't a
 * decimal of at most two places is shown as it came.
 */
export function formatMoney(value: string | null | undefined): string {
  if (value == null || value === "") return "—";
  const match = DECIMAL.exec(value);
  if (!match) return value;
  const [, sign, whole, fraction = ""] = match;
  const grouped = whole.replace(/^0+(?=\d)/, "").replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${sign}${grouped}.${fraction.padEnd(2, "0")}`;
}

/** The decimal string with its sign flipped (zero stays unsigned). */
export function negateMoney(value: string): string {
  if (value.startsWith("-")) return value.slice(1);
  return /^[0.]*$/.test(value) ? value : `-${value}`;
}

export function formatRate(value: string | null | undefined): string {
  if (value == null) return "—";
  const n = Number(value);
  return Number.isFinite(n) ? `${n}%` : value;
}


/**
 * The sum of two server decimal strings (at most two places each), worked in whole cents so no
 * float error creeps in. Returned as a decimal string with two places.
 */
export function addMoney(a: string, b: string): string {
  const cents = (v: string): bigint => {
    const m = DECIMAL.exec(v);
    if (!m) return 0n;
    const n = BigInt(m[2]) * 100n + BigInt((m[3] ?? "").padEnd(2, "0") || "0");
    return m[1] ? -n : n;
  };
  const total = cents(a) + cents(b);
  const abs = total < 0n ? -total : total;
  const frac = (abs % 100n).toString().padStart(2, "0");
  return `${total < 0n ? "-" : ""}${abs / 100n}.${frac}`;
}
