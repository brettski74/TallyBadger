import { useState, type FormEvent } from "react";

import type { Account } from "../api/accounts";
import { errorText } from "../api/errors";
import { type Loan, type LoanRenewInput, renewLoan } from "../api/loans";
import type { Party } from "../api/parties";
import { useCan } from "../auth/permissions";
import { formChordKeyDown } from "../lib/keyboardChords";
import { AdjustmentAccountField, useAdjustmentAccount } from "./AdjustmentAccountField";
import { LoanRenewalGuide } from "./LoanRenewalGuide";

interface Props {
  loan: Loan;
  accounts: Account[];
  /** A new adjustment account was created (so the app can refresh its accounts list). */
  onAccountCreated?: (account: Account) => void;
  parties: Party[];
  /** The Renewal, once created. */
  onRenewed: (renewal: Loan) => void;
}

function iso(y: number, m: number, d: number): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${y}-${pad(m)}-${pad(d)}`;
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
export function LoanRenewSection({ loan, accounts, parties, onRenewed, onAccountCreated }: Props) {
  const canManage = useCan()("loans:manage");
  const [open, setOpen] = useState(false);
  const [name, setName] = useState(loan.name);
  const [lenderId, setLenderId] = useState(String(loan.lender_party_id));
  const [lenderBalance, setLenderBalance] = useState(loan.current_balance);
  const [rate, setRate] = useState(rateText(loan.current_rate));
  const [payment, setPayment] = useState(loan.current_payment ?? "");
  const defaults = loan.renewal_defaults;
  const [maturity, setMaturity] = useState(defaults.maturity_date);
  const [firstPayment, setFirstPayment] = useState(defaults.first_payment_date);
  const [chosenAccount, setChosenAccount] = useState<"reuse" | "new" | null>(null);
  const [newAccountName, setNewAccountName] = useState(defaults.new_account_name);
  const adjustment = useAdjustmentAccount("expense", onAccountCreated);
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
    setBusy(true);
    setError(null);
    try {
      const adjustmentAccountId = await adjustment.resolve();
      if (adjustmentAccountId) input.adjustment_account_id = adjustmentAccountId;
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
      <LoanRenewalGuide />
      <form
        className="loan-renew-form"
        aria-label="Renew Loan"
        onSubmit={(e) => void submit(e)}
        onKeyDown={formChordKeyDown()}
      >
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
        <AdjustmentAccountField
          label="Closing adjustment account"
          state={adjustment}
          accounts={adjustmentAccounts}
          emptyLabel={`${loan.interest_account_name} (interest expense)`}
        />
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
