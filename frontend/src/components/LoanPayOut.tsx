import { useEffect, useRef, useState, type FormEvent } from "react";

import type { Account } from "../api/accounts";
import { errorText } from "../api/errors";
import { type Loan, type LoanPayoutInput, PayoutBalanceError, payOutLoan } from "../api/loans";
import { useCan } from "../auth/permissions";

interface Props {
  loan: Loan;
  accounts: Account[];
  /** The Loan after it was paid out. */
  onChanged: (loan: Loan) => void;
}

const money = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

function formatMoney(value: string): string {
  const n = Number(value);
  return Number.isFinite(n) ? money.format(n) : value;
}

/**
 * A Loan's Pay out action (#388): end it before maturity with any prepayment penalty. The
 * server posts the Interest charges to the payout date, the penalty, then closes the Loan with a
 * reconciliation to zero. If something is still owed (usually the payout payment isn't posted
 * yet) it refuses with the remaining balance; the dialog shows it and lets the owner name an
 * account to absorb it. Hidden without `loans:manage` and once the Loan is paid out
 * or renewed.
 */
export function LoanPayOut({ loan, accounts, onChanged }: Props) {
  const can = useCan();
  const [open, setOpen] = useState(false);
  if (!can("loans:manage") || loan.payout_date || loan.renewal_loan_id != null) return null;
  return (
    <div className="loan-payout">
      <button type="button" className="button-secondary" onClick={() => setOpen(true)}>
        Pay out…
      </button>
      {open && (
        <PayOutDialog
          loan={loan}
          accounts={accounts}
          onClose={() => setOpen(false)}
          onPaidOut={(l) => {
            setOpen(false);
            onChanged(l);
          }}
        />
      )}
    </div>
  );
}

interface DialogProps {
  loan: Loan;
  accounts: Account[];
  onClose: () => void;
  onPaidOut: (loan: Loan) => void;
}

function PayOutDialog({ loan, accounts, onClose, onPaidOut }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const close = useRef(onClose);
  close.current = onClose;
  const [payoutDate, setPayoutDate] = useState("");
  const [penaltyAmount, setPenaltyAmount] = useState("");
  const [penaltyAccountId, setPenaltyAccountId] = useState("");
  const [adjustmentAccountId, setAdjustmentAccountId] = useState("");
  const [remaining, setRemaining] = useState<{ balance: string; on: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const el = ref.current;
    if (el && !el.open) el.showModal();
    // Escape closes only this dialog, not the Loan view underneath (its listener is on document).
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        close.current();
      }
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, []);

  const active = accounts.filter((a) => a.is_active && a.id !== loan.liability_account_id);
  const expenseAccounts = active.filter((a) => a.type === "expense");

  async function submit(e: FormEvent) {
    e.preventDefault();
    const input: LoanPayoutInput = { payout_date: payoutDate };
    if (penaltyAmount.trim()) {
      input.penalty_amount = penaltyAmount.trim();
      input.penalty_account_id = Number(penaltyAccountId);
    }
    if (remaining && adjustmentAccountId) input.adjustment_account_id = Number(adjustmentAccountId);
    setBusy(true);
    setError(null);
    try {
      onPaidOut(await payOutLoan(loan.id, input));
    } catch (err) {
      if (err instanceof PayoutBalanceError) {
        setRemaining({ balance: err.remainingBalance, on: payoutDate });
      } else {
        setError(errorText(err, "Could not pay out the Loan"));
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <dialog ref={ref} className="cheque-dialog" aria-labelledby="loan-payout-title" onClose={onClose}>
      <form className="cheque-dialog-inner loan-payout-form" onSubmit={(e) => void submit(e)}>
        <h2 id="loan-payout-title">Pay out {loan.name}</h2>
        <p className="muted">
          Interest is charged to the payout date, any penalty is posted, and the Loan closes with a reconciliation to
          zero.
        </p>
        <label>
          Payout date
          <input
            type="date"
            required
            max={loan.maturity_date}
            value={payoutDate}
            onChange={(e) => {
              setPayoutDate(e.target.value);
              setRemaining(null);
            }}
          />
        </label>
        <label>
          Prepayment penalty
          <input
            inputMode="decimal"
            value={penaltyAmount}
            onChange={(e) => {
              setPenaltyAmount(e.target.value);
              setRemaining(null);
            }}
          />
        </label>
        <label>
          Penalty expense account
          <select
            required={penaltyAmount.trim() !== ""}
            value={penaltyAccountId}
            onChange={(e) => setPenaltyAccountId(e.target.value)}
          >
            <option value="">—</option>
            {expenseAccounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
          </select>
        </label>
        {remaining && (
          <fieldset aria-label="Remaining balance" className="loan-opening-difference">
            <legend>Remaining balance</legend>
            <p>
              {formatMoney(remaining.balance)} is still owed at {remaining.on} after the Interest charges and
              penalty. Usually that means the payout payment isn't posted yet: post it and pay out again, or choose an
              account to absorb the remaining balance.
            </p>
            <label>
              Account to absorb the remaining balance
              <select required value={adjustmentAccountId} onChange={(e) => setAdjustmentAccountId(e.target.value)}>
                <option value="">—</option>
                {active.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                  </option>
                ))}
              </select>
            </label>
          </fieldset>
        )}
        {error && <p className="error-text">{error}</p>}
        <div className="dialog-actions">
          <button type="button" className="button-secondary" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" disabled={busy}>
            Pay out
          </button>
        </div>
      </form>
    </dialog>
  );
}
