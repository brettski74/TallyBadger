import { useState } from "react";
import { Trash2 } from "lucide-react";

import { errorText } from "../api/errors";
import { formChordKeyDown } from "../lib/keyboardChords";
import {
  Compounding,
  OddDaysMethod,
  Loan,
  LoanChangeInput,
  LoanPatchInput,
  PaymentFrequency,
  RateChangePolicy,
  addLoanChange,
  deleteLoanChange,
  getLoan,
  patchLoan,
} from "../api/loans";
import { COMPOUNDING_LABELS, FREQUENCY_LABELS, ODD_DAYS_LABELS, POLICY_LABELS, formatMoney, formatRate } from "./loanLabels";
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
  return patch;
}

interface TermsProps {
  loan: Loan;
  onSaved: (loan: Loan) => void;
  onCancel: () => void;
}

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

  const text = (key: keyof TermsForm, label: string, type = "text", inputMode?: "decimal" | "numeric") => (
    <label className="cheque-form-col">
      {label}
      <input
        type={type}
        inputMode={inputMode}
        value={form[key] as string}
        onChange={(e) => field(key, e.target.value)}
      />
    </label>
  );

  return (
    <form
      aria-label="Edit loan terms"
      className="loan-terms-form"
      noValidate
      onKeyDown={formChordKeyDown(() => setForm(initial))}
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <p className="muted">
        Correcting terms recomputes Interest charges from the earliest date they affect. Nothing on or before the
        latest Loan reconciliation can change.
      </p>
      <label className="cheque-form-summary">
        Name
        <input type="text" value={form.name} onChange={(e) => field("name", e.target.value)} />
      </label>
      <div className="cheque-form-grid">
        {text("maturity_date", "Maturity date", "date")}
        {text("amortization_months", "Amortization (months)", "text", "numeric")}
        <label className="cheque-form-col">
          Compounding
          <select value={form.compounding} onChange={(e) => field("compounding", e.target.value as Compounding)}>
            {(Object.keys(COMPOUNDING_LABELS) as Compounding[]).map((c) => (
              <option key={c} value={c}>
                {COMPOUNDING_LABELS[c]}
              </option>
            ))}
          </select>
        </label>
        <label className="cheque-form-col">
          Odd-days interest
          <select
            value={form.odd_days_method}
            onChange={(e) => field("odd_days_method", e.target.value as OddDaysMethod)}
          >
            {(Object.keys(ODD_DAYS_LABELS) as OddDaysMethod[]).map((m) => (
              <option key={m} value={m}>
                {ODD_DAYS_LABELS[m]}
              </option>
            ))}
          </select>
        </label>
        <label className="cheque-form-col">
          Payment frequency
          <select
            value={form.payment_frequency}
            onChange={(e) => field("payment_frequency", e.target.value as PaymentFrequency)}
          >
            {(Object.keys(FREQUENCY_LABELS) as PaymentFrequency[]).map((f) => (
              <option key={f} value={f}>
                {FREQUENCY_LABELS[f]}
              </option>
            ))}
          </select>
        </label>
        {text("first_payment_date", "First payment date", "date")}
        {form.payment_frequency === "semi_monthly" && text("second_payment_day", "Second payment day", "text", "numeric")}
        {text("annual_rate", "Opening rate (%)", "text", "decimal")}
        {text("payment", "Opening payment", "text", "decimal")}
        <label className="cheque-form-col">
          Rate change
          <select
            value={form.rate_change_policy}
            onChange={(e) => field("rate_change_policy", e.target.value as RateChangePolicy)}
          >
            {(Object.keys(POLICY_LABELS) as RateChangePolicy[]).map((p) => (
              <option key={p} value={p}>
                {POLICY_LABELS[p]}
              </option>
            ))}
          </select>
        </label>
        {text("grace_days", "Grace period (days)", "text", "numeric")}
      </div>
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
