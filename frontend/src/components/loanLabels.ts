import type { Compounding, InterestAdjustmentMode, LoanStatus, PaymentFrequency, RateChangePolicy } from "../api/loans";

// Display labels and formats shared by the Loans tab's components.

export const STATUS_LABELS: Record<LoanStatus, string> = { active: "Active", matured: "Matured", paid_out: "Paid out" };
export const COMPOUNDING_LABELS: Record<Compounding, string> = {
  monthly: "Monthly",
  semi_annual: "Semi-annual",
  annual: "Annual",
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

const money = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

export function formatMoney(value: string | null | undefined): string {
  if (value == null || value === "") return "—";
  const n = Number(value);
  return Number.isFinite(n) ? money.format(n) : value;
}

export function formatRate(value: string | null | undefined): string {
  if (value == null) return "—";
  const n = Number(value);
  return Number.isFinite(n) ? `${n}%` : value;
}

