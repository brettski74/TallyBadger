import { useState, type FormEvent } from "react";

import type { Account } from "../api/accounts";
import { errorText } from "../api/errors";
import { type Loan, type LoanRenewInput, renewLoan } from "../api/loans";
import type { Party } from "../api/parties";
import { useCan } from "../auth/permissions";

interface Props {
  loan: Loan;
  accounts: Account[];
  parties: Party[];
  /** The Renewal, once created. */
  onRenewed: (renewal: Loan) => void;
}

function parse(iso: string): [number, number, number] {
  const [y, m, d] = iso.split("-").map(Number);
  return [y, m, d];
}

function iso(y: number, m: number, d: number): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${y}-${pad(m)}-${pad(d)}`;
}

/** `date` plus `months` calendar months, the day clamped to the month's last day. */
function addMonths(date: string, months: number): string {
  const [y, m, d] = parse(date);
  const index = y * 12 + (m - 1) + months;
  const year = Math.floor(index / 12);
  const month = (index % 12) + 1;
  const last = new Date(Date.UTC(year, month, 0)).getUTCDate();
  return iso(year, month, Math.min(d, last));
}

function addDays(date: string, days: number): string {
  const [y, m, d] = parse(date);
  const t = new Date(Date.UTC(y, m - 1, d + days));
  return iso(t.getUTCFullYear(), t.getUTCMonth() + 1, t.getUTCDate());
}

function wholeMonths(start: string, end: string): number {
  const [y1, m1, d1] = parse(start);
  const [y2, m2, d2] = parse(end);
  return (y2 - y1) * 12 + (m2 - m1) - (d2 < d1 ? 1 : 0);
}

/** The first payment one period after maturity, at the maturing Loan's frequency. */
function firstPaymentAfter(loan: Loan): string {
  switch (loan.payment_frequency) {
    case "weekly":
    case "accelerated_weekly":
      return addDays(loan.maturity_date, 7);
    case "fortnightly":
    case "accelerated_fortnightly":
      return addDays(loan.maturity_date, 14);
    default:
      return addMonths(loan.maturity_date, 1);
  }
}

/** Today in the browser's time zone, as YYYY-MM-DD. */
function localToday(): string {
  const d = new Date();
  return iso(d.getFullYear(), d.getMonth() + 1, d.getDate());
}

function rateText(rate: string | null): string {
  return rate == null ? "" : String(Number(rate));
}

/**
 * A matured Loan's Renew action (#387): records the closing Loan reconciliation at the lender's
 * balance and creates the Renewal, prefilled from the maturing Loan so only what changed is
 * entered. The account choice follows the lender (reuse for the same one, new for another)
 * until the user picks one. Hidden without `loans:manage`, before maturity, and once renewed or
 * paid out.
 */
export function LoanRenewSection({ loan, accounts, parties, onRenewed }: Props) {
  const canManage = useCan()("loans:manage");
  const [open, setOpen] = useState(false);
  const [name, setName] = useState(loan.name);
  const [lenderId, setLenderId] = useState(String(loan.lender_party_id));
  const [lenderBalance, setLenderBalance] = useState(loan.current_balance);
  const [rate, setRate] = useState(rateText(loan.current_rate));
  const [payment, setPayment] = useState(loan.current_payment ?? "");
  const [maturity, setMaturity] = useState(() =>
    addMonths(loan.maturity_date, Math.max(1, wholeMonths(loan.start_date, loan.maturity_date))),
  );
  const [firstPayment, setFirstPayment] = useState(() => firstPaymentAfter(loan));
  const [chosenAccount, setChosenAccount] = useState<"reuse" | "new" | null>(null);
  const [newAccountName, setNewAccountName] = useState(`${loan.liability_account_name} from ${loan.maturity_date}`);
  const [adjustmentAccountId, setAdjustmentAccountId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const renewable = loan.renewal_loan_id == null && loan.payout_date == null && loan.maturity_date <= localToday();
  if (!canManage || !renewable) return null;

  const account = chosenAccount ?? (Number(lenderId) === loan.lender_party_id ? "reuse" : "new");
  const lenders = parties.filter((p) => p.is_active || p.id === loan.lender_party_id);
  const adjustmentAccounts = accounts.filter(
    (a) => a.is_active && a.id !== loan.liability_account_id && a.id !== loan.interest_account_id,
  );

  async function submit(e: FormEvent) {
    e.preventDefault();
    const input: LoanRenewInput = {
      name: name.trim(),
      lender_party_id: Number(lenderId),
      lender_balance: lenderBalance.trim(),
      annual_rate: rate.trim(),
      maturity_date: maturity,
      first_payment_date: firstPayment,
      account,
    };
    if (payment.trim()) input.payment = payment.trim();
    if (account === "new") input.new_account_name = newAccountName.trim();
    if (adjustmentAccountId) input.adjustment_account_id = Number(adjustmentAccountId);
    setBusy(true);
    setError(null);
    try {
      onRenewed(await renewLoan(loan.id, input));
      setOpen(false);
    } catch (err) {
      setError(errorText(err, `Could not renew Loan "${loan.name}"`));
    } finally {
      setBusy(false);
    }
  }

  if (!open) {
    return (
      <div className="loan-renew">
        <button type="button" className="button-secondary" onClick={() => setOpen(true)}>
          Renew…
        </button>
      </div>
    );
  }

  return (
    <section className="loan-renew" aria-labelledby="loan-renew-title">
      <h3 id="loan-renew-title">Renew</h3>
      <p className="muted">
        Records the lender's balance at maturity ({loan.maturity_date}) as the closing Loan reconciliation, then
        creates the Renewal from it. Amortization, payment frequency, compounding and the rate-change policy carry
        over.
      </p>
      <form className="loan-renew-form" aria-label="Renew Loan" onSubmit={(e) => void submit(e)}>
        <label>
          Name
          <input required value={name} onChange={(e) => setName(e.target.value)} />
        </label>
        <label>
          Lender
          <select value={lenderId} onChange={(e) => setLenderId(e.target.value)}>
            {lenders.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Lender balance at maturity
          <input inputMode="decimal" required value={lenderBalance} onChange={(e) => setLenderBalance(e.target.value)} />
        </label>
        <label>
          Closing adjustment account
          <select value={adjustmentAccountId} onChange={(e) => setAdjustmentAccountId(e.target.value)}>
            <option value="">{loan.interest_account_name} (interest expense)</option>
            {adjustmentAccounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Annual rate (%)
          <input inputMode="decimal" required value={rate} onChange={(e) => setRate(e.target.value)} />
        </label>
        <label>
          Payment
          <input
            inputMode="decimal"
            placeholder="Standard payment"
            value={payment}
            onChange={(e) => setPayment(e.target.value)}
          />
        </label>
        <label>
          New maturity date
          <input type="date" required value={maturity} onChange={(e) => setMaturity(e.target.value)} />
        </label>
        <label>
          First payment date
          <input type="date" required value={firstPayment} onChange={(e) => setFirstPayment(e.target.value)} />
        </label>
        <fieldset className="loan-renew-account">
          <legend>Liability account</legend>
          <label>
            <input
              type="radio"
              name="loan-renew-account"
              checked={account === "reuse"}
              onChange={() => setChosenAccount("reuse")}
            />
            Reuse {loan.liability_account_name}
          </label>
          <label>
            <input
              type="radio"
              name="loan-renew-account"
              checked={account === "new"}
              onChange={() => setChosenAccount("new")}
            />
            New liability account
          </label>
          {account === "new" && (
            <label>
              New account name
              <input required value={newAccountName} onChange={(e) => setNewAccountName(e.target.value)} />
            </label>
          )}
        </fieldset>
        <div className="loan-renew-actions">
          <button type="submit" disabled={busy}>
            Renew
          </button>
          <button type="button" className="button-secondary" disabled={busy} onClick={() => setOpen(false)}>
            Cancel
          </button>
        </div>
      </form>
      {error && <p className="error-text">{error}</p>}
    </section>
  );
}
