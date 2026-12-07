import type { AuditFields } from "./audit";
import { apiFetch } from "./http";
import { getApiBase } from "./baseUrl";
import { messageFromErrorBody } from "./errors";

export type LoanStatus = "active" | "matured" | "paid_out";
export type Compounding = "monthly" | "semi_annual" | "annual";
/** How interest is charged for an interval that isn't exactly one scheduled period. */
export type OddDaysMethod = "simple" | "compound";
export type PaymentFrequency =
  | "monthly"
  | "semi_monthly"
  | "fortnightly"
  | "weekly"
  | "accelerated_fortnightly"
  | "accelerated_weekly";
export type InterestAdjustmentMode = "separate" | "deducted_from_advance";
export type RateChangePolicy = "held" | "recalculated";

/** What a Loan's payment and Amortization schedule are worked out from (`POST /loans/preview`). Rates are percentages. */
export interface LoanTermsInput {
  start_date: string;
  maturity_date: string;
  amortization_months: number;
  compounding: Compounding;
  odd_days_method: OddDaysMethod;
  payment_frequency: PaymentFrequency;
  first_payment_date: string;
  second_payment_day?: number | null;
  /** How a new advance's interest adjustment is paid; null for none. Its date is one period before the first payment. */
  interest_adjustment_mode?: InterestAdjustmentMode | null;
  opening_balance: string;
  annual_rate: string;
  /** The lender's payment; omitted, the standard payment is used. */
  payment?: string | null;
}

export interface LoanCreateInput extends LoanTermsInput {
  name: string;
  lender_party_id: number;
  liability_account_id: number;
  interest_account_id: number;
  advance_date?: string | null;
  original_principal?: string | null;
  rate_change_policy?: RateChangePolicy;
  grace_days?: number;
  /** Absorbs any difference between the account balance and the opening balance at the start date. */
  adjustment_account_id?: number | null;
}

export interface ScheduleRow {
  date: string;
  kind: "payment" | "interest_adjustment";
  payment: string;
  interest: string;
  principal: string;
  balance: string;
}

/** `POST /loans/preview`: the terms, and optionally the lender's balance after the first payment to check them against. */
export interface LoanPreviewInput extends LoanTermsInput {
  first_payment_balance?: string | null;
}

/** Terms that differ from those given and reproduce the lender's balance after the first payment. */
export interface FirstPaymentSuggestion {
  start_date: string;
  odd_days_method: OddDaysMethod;
  calculated_balance: string;
}

export interface FirstPaymentCheck {
  first_payment_date: string;
  lender_balance: string;
  calculated_balance: string;
  /** Ours less the lender's. */
  difference: string;
  matches: boolean;
  suggestions: FirstPaymentSuggestion[];
}

export interface LoanPreview {
  standard_payment: string;
  payment: string;
  rows: ScheduleRow[];
  balance_at_maturity: string;
  first_payment_check?: FirstPaymentCheck | null;
}

export interface LoanChange extends AuditFields {
  id: number;
  effective_date: string;
  annual_rate: string | null;
  payment: string | null;
}

export interface LoanReconciliation extends AuditFields {
  id: number;
  reconciled_on: string;
  lender_balance: string;
  adjustment_amount: string;
  adjustment_account_id: number | null;
  adjustment_account_name: string | null;
  adjustment_entry_id: number | null;
}

export interface Loan extends AuditFields {
  id: number;
  name: string;
  status: LoanStatus;
  lender_party_id: number;
  lender_name: string;
  liability_account_id: number;
  liability_account_name: string;
  interest_account_id: number;
  interest_account_name: string;
  start_date: string;
  advance_date: string | null;
  original_principal: string | null;
  interest_adjustment_date: string | null;
  interest_adjustment_mode: InterestAdjustmentMode | null;
  maturity_date: string;
  amortization_months: number;
  compounding: Compounding;
  odd_days_method: OddDaysMethod;
  payment_frequency: PaymentFrequency;
  first_payment_date: string;
  second_payment_day: number | null;
  rate_change_policy: RateChangePolicy;
  grace_days: number;
  predecessor_loan_id: number | null;
  predecessor_loan_name: string | null;
  /** The Loan that renewed this one (#387), if any. */
  renewal_loan_id: number | null;
  renewal_loan_name: string | null;
  payout_date: string | null;
  current_rate: string | null;
  current_payment: string | null;
  current_balance: string;
  changes: LoanChange[];
  reconciliations: LoanReconciliation[];
  /** Live warnings, acknowledged ones included (#386). */
  warnings: LoanWarning[];
  /** Unacknowledged warnings. */
  warning_count: number;
  /** What Renew starts from (#387), worked out by the server. */
  renewal_defaults: LoanRenewalDefaults;
}

export interface LoanRenewalDefaults {
  /** The same term again from the maturity date. */
  maturity_date: string;
  /** One payment period after the maturity date. */
  first_payment_date: string;
  amortization_months: number;
  new_account_name: string;
}

export type LoanWarningKind =
  | "missed_payment"
  | "short_payment"
  | "prepayment"
  | "payment_below_interest"
  | "matured_with_balance";

/** A warning worked out live from the schedule and the account (#386); only its acknowledgement is stored. */
export interface LoanWarning {
  /** `<kind>:<YYYY-MM-DD>`. */
  key: string;
  kind: LoanWarningKind;
  date: string;
  message: string;
  /** Shown as information (a prepayment) rather than as a problem. */
  information: boolean;
  acknowledged: boolean;
  acknowledged_by: string | null;
  acknowledged_at: string | null;
}

/** `POST /loans` refused because the account balance at the start date differs from the opening balance. */
export class OpeningDifferenceError extends Error {
  readonly accountBalance: string;
  readonly openingBalance: string;
  readonly difference: string;

  constructor(detail: { message: string; account_balance: string; opening_balance: string; difference: string }) {
    super(detail.message);
    this.name = "OpeningDifferenceError";
    this.accountBalance = detail.account_balance;
    this.openingBalance = detail.opening_balance;
    this.difference = detail.difference;
  }
}

/** `POST /loans/{id}/payout` refused: closing to zero would leave this balance and no account was named (#388). */
export class PayoutBalanceError extends Error {
  readonly remainingBalance: string;

  constructor(detail: { message: string; remaining_balance: string }) {
    super(detail.message);
    this.name = "PayoutBalanceError";
    this.remainingBalance = detail.remaining_balance;
  }
}

async function json<T>(response: Response): Promise<T> {
  if (!response.ok) {
    let data: unknown = null;
    try {
      data = await response.json();
    } catch {
      /* no JSON body */
    }
    const detail = (data as { detail?: unknown } | null)?.detail as Record<string, string> | undefined;
    if (response.status === 422 && detail && detail.code === "opening_difference") {
      throw new OpeningDifferenceError(detail as never);
    }
    if (response.status === 422 && detail && detail.code === "payout_remaining_balance") {
      throw new PayoutBalanceError(detail as never);
    }
    throw new Error(messageFromErrorBody(data) ?? `Request failed (${response.status})`);
  }
  return (await response.json()) as T;
}

function send(path: string, body: unknown): Promise<Response> {
  return apiFetch(`${getApiBase()}/loans${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function listLoans(status?: LoanStatus): Promise<Loan[]> {
  const query = status ? `?status=${encodeURIComponent(status)}` : "";
  const data = await json<{ loans?: Loan[] }>(await apiFetch(`${getApiBase()}/loans${query}`));
  return data.loans ?? [];
}

export interface LoanRegister {
  loans: Loan[];
  /** Loans of any status with unacknowledged warnings: the Loans tab badge (#386). */
  loans_with_warnings: number;
}

/** `GET /loans`: the Loans with `status` (any when omitted) and the badge total. */
export async function listLoanRegister(status?: LoanStatus): Promise<LoanRegister> {
  const query = status ? `?status=${encodeURIComponent(status)}` : "";
  const data = await json<Partial<LoanRegister>>(await apiFetch(`${getApiBase()}/loans${query}`));
  return { loans: data.loans ?? [], loans_with_warnings: data.loans_with_warnings ?? 0 };
}

/** Acknowledges one of the Loan's live warnings; returns the updated Loan (#386). */
export async function acknowledgeLoanWarning(loanId: number, key: string): Promise<Loan> {
  return json(await send(`/${loanId}/warnings/${encodeURIComponent(key)}/acknowledge`, {}));
}

export async function getLoan(id: number): Promise<Loan> {
  return json(await apiFetch(`${getApiBase()}/loans/${id}`));
}

export async function previewLoan(terms: LoanPreviewInput): Promise<LoanPreview> {
  return json(await send("/preview", terms));
}

/** Just the terms the standard payment is worked out from: no dates needed. */
export interface StandardPaymentInput {
  opening_balance: string;
  annual_rate: string;
  compounding: Compounding;
  payment_frequency: PaymentFrequency;
  amortization_months: number;
}

export async function standardLoanPayment(input: StandardPaymentInput): Promise<{ standard_payment: string }> {
  return json(await send("/standard-payment", input));
}

export async function createLoan(input: LoanCreateInput): Promise<Loan> {
  return json(await send("", input));
}

/** `POST /loans/{id}/renew` (#387). Omitted fields are filled in from the maturing Loan. */
export interface LoanRenewInput {
  lender_balance: string;
  annual_rate: string;
  maturity_date: string;
  first_payment_date: string;
  payment?: string;
  name?: string;
  lender_party_id?: number;
  /** Defaults to `reuse` for the same lender, `new` for another. */
  account?: "reuse" | "new";
  new_account_name?: string;
  adjustment_account_id?: number;
}

/** Close the matured Loan at the lender's balance and create its Renewal; returns the Renewal. */
export async function renewLoan(id: number, input: LoanRenewInput): Promise<Loan> {
  return json(await send(`/${id}/renew`, input));
}

/** `POST /loans/{id}/changes` (#385): a new rate, a new payment, or both, from `effective_date`. */
export interface LoanChangeInput {
  effective_date: string;
  annual_rate?: string;
  payment?: string;
}

/** `PATCH /loans/{id}` (#385): corrected terms; `annual_rate` and `payment` correct the opening change. */
export type LoanPatchInput = Partial<
  Pick<
    LoanCreateInput,
    | "name"
    | "lender_party_id"
    | "interest_account_id"
    | "advance_date"
    | "original_principal"
    | "maturity_date"
    | "amortization_months"
    | "compounding"
    | "odd_days_method"
    | "payment_frequency"
    | "first_payment_date"
    | "second_payment_day"
    | "interest_adjustment_mode"
    | "rate_change_policy"
    | "grace_days"
    | "annual_rate"
    | "payment"
  >
>;

export async function addLoanChange(loanId: number, input: LoanChangeInput): Promise<Loan> {
  return json(await send(`/${loanId}/changes`, input));
}

export async function deleteLoanChange(loanId: number, changeId: number): Promise<void> {
  const response = await apiFetch(`${getApiBase()}/loans/${loanId}/changes/${changeId}`, { method: "DELETE" });
  if (!response.ok) await json(response);
}

export async function patchLoan(loanId: number, input: LoanPatchInput): Promise<Loan> {
  return json(
    await apiFetch(`${getApiBase()}/loans/${loanId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    }),
  );
}

export type ActualRowKind =
  | "payment"
  | "interest_charge"
  | "reconciliation_adjustment"
  | "balance_transfer"
  | "prepayment_penalty"
  | "other";

/** A journal entry on the Loan's account. `amount` is the change to the balance owed (positive: more owed). */
export interface ActualRow {
  date: string;
  kind: ActualRowKind;
  entry_id: number;
  description: string;
  amount: string;
  balance: string;
}

export interface YearInterest {
  year: number;
  posted_interest: string;
  /** Projected rows' interest in the year, plus (in the as-of year) the unposted interest. */
  projected_interest: string;
}

/** `GET /loans/{id}/schedule`: actual rows to `as_of` (today, within the Loan), then the projection. */
export interface LoanSchedule {
  loan_id: number;
  as_of: string;
  actual_rows: ActualRow[];
  unposted_interest: string;
  projected_rows: ScheduleRow[];
  interest_by_year: YearInterest[];
  balance_at_maturity: string;
}

export async function getLoanSchedule(id: number): Promise<LoanSchedule> {
  return json(await apiFetch(`${getApiBase()}/loans/${id}/schedule`));
}

export function loanScheduleCsvUrl(id: number): string {
  return `${getApiBase()}/loans/${id}/schedule?format=csv`;
}

/** Post the Loan's Interest charges up to `asOf` (not after today), with a partial one on it (#382). */
export async function postInterestToDate(id: number, asOf: string): Promise<Loan> {
  return json(await send(`/${id}/interest-charges`, { as_of: asOf }));
}

export interface LoanReconciliationInput {
  reconciled_on: string;
  lender_balance: string;
  /** Absorbs any difference; omitted, the Loan's interest expense account. */
  adjustment_account_id?: number;
}

/** Records a Loan reconciliation; returns the updated Loan. */
export async function reconcileLoan(loanId: number, input: LoanReconciliationInput): Promise<Loan> {
  return json(await send(`/${loanId}/reconciliations`, input));
}

export interface LoanPayoutInput {
  payout_date: string;
  penalty_amount?: string;
  penalty_account_id?: number;
  /** Absorbs a remaining balance; without it a non-zero one throws `PayoutBalanceError`. */
  adjustment_account_id?: number;
}

/** Pays the Loan out early (#388): charges to the date, the penalty, a closing reconciliation to zero. */
export async function payOutLoan(loanId: number, input: LoanPayoutInput): Promise<Loan> {
  return json(await send(`/${loanId}/payout`, input));
}

/** Removes the Loan's latest reconciliation (never the opening one). */
export async function removeLoanReconciliation(loanId: number, reconciliationId: number): Promise<void> {
  const response = await apiFetch(`${getApiBase()}/loans/${loanId}/reconciliations/${reconciliationId}`, {
    method: "DELETE",
  });
  if (!response.ok) await json<never>(response);
}
