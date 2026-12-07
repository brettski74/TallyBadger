import { useState } from "react";
import { Trash2 } from "lucide-react";

import { errorText } from "../api/errors";
import { helpLastTabOrder } from "../lib/helpLastTabOrder";
import { formChordKeyDown } from "../lib/keyboardChords";
import {
  InterestAdjustmentMode,
  Loan,
  LoanChangeInput,
  LoanPatchInput,
  addLoanChange,
  deleteLoanChange,
  getLoan,
  patchLoan,
} from "../api/loans";
import type { Compounding, OddDaysMethod, PaymentFrequency, RateChangePolicy } from "../api/loans";
import {
  ADJUSTMENT_MODE_LABELS,
  COMPOUNDING_LABELS,
  FREQUENCY_LABELS,
  ODD_DAYS_LABELS,
  POLICY_LABELS,
  formatMoney,
  formatRate,
} from "./loanLabels";
import { LoanField } from "./LoanField";
import { LOAN_FIELD_HELP } from "./loanFieldHelp";
import { TableRowIconButton } from "./TableRowIconButton";

interface ChangesProps {
  loan: Loan;
  canManage: boolean;
  onChanged: (loan: Loan) => void;
}

/**
 * A Loan's rate and payment changes (#385): the list, and with `loans:manage` add and delete.
 * The opening change (dated the start date) is part of the terms and is never deleted here.
 * A rate change without a payment shows "Unchanged": the payment in effect carries on (held).
 */
export function LoanChangesSection({ loan, canManage, onChanged }: ChangesProps) {
  const [effectiveDate, setEffectiveDate] = useState("");
  const [rate, setRate] = useState("");
  const [payment, setPayment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(action: () => Promise<Loan>) {
    setBusy(true);
    setError(null);
    try {
      onChanged(await action());
      return true;
    } catch (err) {
      setError(errorText(err, "Could not change the Loan"));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function add() {
    const input: LoanChangeInput = { effective_date: effectiveDate };
    if (rate.trim()) input.annual_rate = rate.trim();
    if (payment.trim()) input.payment = payment.trim();
    if (await run(() => addLoanChange(loan.id, input))) {
      setEffectiveDate("");
      setRate("");
      setPayment("");
    }
  }

  const ready = effectiveDate !== "" && (rate.trim() !== "" || payment.trim() !== "") && !busy;

  return (
    <section className="loan-changes" aria-labelledby="loan-changes-title">
      <h3 id="loan-changes-title">Rate and payment changes</h3>
      <table className="journal-table" aria-label="Rate and payment changes">
        <thead>
          <tr>
            <th>Effective date</th>
            <th>Rate</th>
            <th>Payment</th>
            {canManage && <th>Actions</th>}
          </tr>
        </thead>
        <tbody>
          {loan.changes.map((c) => (
            <tr key={c.id}>
              <td>{c.effective_date}</td>
              <td>{c.annual_rate == null ? "Unchanged" : formatRate(c.annual_rate)}</td>
              <td>{c.payment == null ? "Unchanged" : formatMoney(c.payment)}</td>
              {canManage && (
                <td>
                  {c.effective_date !== loan.start_date && (
                    <div className="table-row-actions">
                      <TableRowIconButton
                        aria-label={`Delete change dated ${c.effective_date}`}
                        title="Delete change"
                        disabled={busy}
                        onClick={() =>
                          void run(async () => {
                            await deleteLoanChange(loan.id, c.id);
                            return getLoan(loan.id);
                          })
                        }
                      >
                        <Trash2 size={18} strokeWidth={2} aria-hidden />
                      </TableRowIconButton>
                    </div>
                  )}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
      {canManage && (
        <fieldset aria-label="Add a change" className="loan-change-form">
          <legend>Add a change</legend>
          <p className="muted">
            A new rate without a payment follows the Loan&apos;s rate-change policy (
            {POLICY_LABELS[loan.rate_change_policy].toLowerCase()}). Interest charges after the date are recomputed.
          </p>
          <div className="cheque-form-grid">
            <label className="cheque-form-col">
              Effective date
              <input type="date" value={effectiveDate} onChange={(e) => setEffectiveDate(e.target.value)} />
            </label>
            <label className="cheque-form-col">
              New rate (%)
              <input type="text" inputMode="decimal" value={rate} onChange={(e) => setRate(e.target.value)} />
            </label>
            <label className="cheque-form-col">
              New payment
              <input type="text" inputMode="decimal" value={payment} onChange={(e) => setPayment(e.target.value)} />
            </label>
            <div className="cheque-form-col">
              <button type="button" disabled={!ready} onClick={() => void add()}>
                Add change
              </button>
            </div>
          </div>
        </fieldset>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}

interface TermsForm {
  name: string;
  maturity_date: string;
  amortization_months: string;
  compounding: Compounding;
  odd_days_method: OddDaysMethod;
  payment_frequency: PaymentFrequency;
  first_payment_date: string;
  second_payment_day: string;
  annual_rate: string;
  payment: string;
  rate_change_policy: RateChangePolicy;
  grace_days: string;
  /** "" for no interest adjustment. */
  interest_adjustment_mode: InterestAdjustmentMode | "";
}

function formOf(loan: Loan): TermsForm {
  const opening = loan.changes[0];
  return {
    name: loan.name,
    maturity_date: loan.maturity_date,
    amortization_months: String(loan.amortization_months),
    compounding: loan.compounding,
    odd_days_method: loan.odd_days_method,
    payment_frequency: loan.payment_frequency,
    first_payment_date: loan.first_payment_date,
    second_payment_day: loan.second_payment_day == null ? "" : String(loan.second_payment_day),
    annual_rate: opening?.annual_rate == null ? "" : String(Number(opening.annual_rate)),
    payment: opening?.payment ?? "",
    rate_change_policy: loan.rate_change_policy,
    grace_days: String(loan.grace_days),
    interest_adjustment_mode: loan.interest_adjustment_mode ?? "",
  };
}

/** Only the fields that differ from the Loan, typed for `PATCH /loans/{id}`. */
function patchOf(before: TermsForm, after: TermsForm): LoanPatchInput {
  const patch: LoanPatchInput = {};
  const changed = (key: keyof TermsForm) => before[key] !== after[key];
  if (changed("name")) patch.name = after.name.trim();
  if (changed("maturity_date")) patch.maturity_date = after.maturity_date;
  if (changed("amortization_months")) patch.amortization_months = Number(after.amortization_months);
  if (changed("compounding")) patch.compounding = after.compounding;
  if (changed("odd_days_method")) patch.odd_days_method = after.odd_days_method;
  if (changed("payment_frequency")) patch.payment_frequency = after.payment_frequency;
  if (changed("first_payment_date")) patch.first_payment_date = after.first_payment_date;
  if (changed("second_payment_day") || (changed("payment_frequency") && after.payment_frequency !== "semi_monthly")) {
    patch.second_payment_day =
      after.payment_frequency === "semi_monthly" && after.second_payment_day.trim()
        ? Number(after.second_payment_day)
        : null;
  }
  if (changed("annual_rate")) patch.annual_rate = after.annual_rate.trim();
  if (changed("payment")) patch.payment = after.payment.trim();
  if (changed("rate_change_policy")) patch.rate_change_policy = after.rate_change_policy;
  if (changed("grace_days")) patch.grace_days = Number(after.grace_days);
  if (changed("interest_adjustment_mode")) patch.interest_adjustment_mode = after.interest_adjustment_mode || null;
  return patch;
}

interface TermsProps {
  loan: Loan;
  onSaved: (loan: Loan) => void;
  onCancel: () => void;
}

// The form sits inside the Loan view, so Tab past its last help moves on rather than wrapping.
const termsTabOrder = helpLastTabOrder({ wrap: false });

/**
 * Correct a Loan's terms (#385). Interest charges are recomputed from the earliest date a
 * correction affects; the server refuses one that reaches back to the latest Loan reconciliation.
 */
export function LoanTermsForm({ loan, onSaved, onCancel }: TermsProps) {
  const [initial] = useState(() => formOf(loan));
  const [form, setForm] = useState(initial);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function field<K extends keyof TermsForm>(key: K, value: TermsForm[K]) {
    setForm((f) => ({ ...f, [key]: value }));
  }

  const patch = patchOf(initial, form);
  const dirty = Object.keys(patch).length > 0;

  async function save() {
    if (!dirty || saving) return;
    setSaving(true);
    setError(null);
    try {
      onSaved(await patchLoan(loan.id, patch));
    } catch (err) {
      setError(errorText(err, "Could not correct the Loan's terms"));
    } finally {
      setSaving(false);
    }
  }

  const text = (
    key: keyof TermsForm,
    label: string,
    help: string,
    type = "text",
    inputMode?: "decimal" | "numeric",
  ) => (
    <LoanField label={label} help={help}>
      {(control) => (
        <input
          {...control}
          type={type}
          inputMode={inputMode}
          value={form[key] as string}
          onChange={(e) => field(key, e.target.value)}
        />
      )}
    </LoanField>
  );

  function choice<K extends keyof TermsForm>(
    key: K,
    label: string,
    help: string,
    labels: Record<string, string>,
    none?: string,
  ) {
    return (
      <LoanField label={label} help={help}>
        {(control) => (
          <select {...control} value={form[key] as string} onChange={(e) => field(key, e.target.value as TermsForm[K])}>
            {none !== undefined && <option value="">{none}</option>}
            {Object.entries(labels).map(([value, text]) => (
              <option key={value} value={value}>
                {text}
              </option>
            ))}
          </select>
        )}
      </LoanField>
    );
  }

  return (
    <form
      aria-label="Edit loan terms"
      className="loan-terms-form"
      noValidate
      onKeyDown={(e) => {
        formChordKeyDown(() => setForm(initial))(e);
        termsTabOrder(e);
      }}
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <p className="muted">
        Correcting terms recomputes Interest charges from the earliest date they affect. Nothing on or before the
        latest Loan reconciliation can change.
      </p>
      {text("name", "Name", LOAN_FIELD_HELP.name)}
      <div className="cheque-form-grid">
        {text("maturity_date", "Maturity date", LOAN_FIELD_HELP.maturity_date, "date")}
        {text("amortization_months", "Amortization (months)", LOAN_FIELD_HELP.amortization_months, "text", "numeric")}
        {choice("payment_frequency", "Payment frequency", LOAN_FIELD_HELP.payment_frequency, FREQUENCY_LABELS)}
        {text("first_payment_date", "First payment date", LOAN_FIELD_HELP.first_payment_date, "date")}
        {form.payment_frequency === "semi_monthly" &&
          text("second_payment_day", "Second payment day", LOAN_FIELD_HELP.second_payment_day, "text", "numeric")}
        {text("annual_rate", "Opening rate (%)", LOAN_FIELD_HELP.annual_rate, "text", "decimal")}
        {text("payment", "Opening payment", LOAN_FIELD_HELP.opening_payment, "text", "decimal")}
      </div>
      <details className="loan-advanced">
        <summary>Advanced</summary>
        <div className="cheque-form-grid">
          {choice("interest_adjustment_mode", "Interest adjustment", LOAN_FIELD_HELP.interest_adjustment, ADJUSTMENT_MODE_LABELS, "None")}
          {choice("compounding", "Compounding", LOAN_FIELD_HELP.compounding, COMPOUNDING_LABELS)}
          {choice("odd_days_method", "Odd-days interest", LOAN_FIELD_HELP.odd_days_method, ODD_DAYS_LABELS)}
          {choice("rate_change_policy", "Rate change", LOAN_FIELD_HELP.rate_change_policy, POLICY_LABELS)}
          {text("grace_days", "Grace period (days)", LOAN_FIELD_HELP.grace_days, "text", "numeric")}
        </div>
      </details>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="dialog-actions">
        <button type="button" className="button-secondary" onClick={onCancel}>
          Cancel
        </button>
        <button type="submit" disabled={!dirty || saving}>
          {saving ? "Saving…" : "Save terms"}
        </button>
      </div>
    </form>
  );
}
