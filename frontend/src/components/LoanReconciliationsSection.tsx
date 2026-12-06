import { useState, type FormEvent } from "react";
import { Trash2 } from "lucide-react";

import type { Account } from "../api/accounts";
import { errorText } from "../api/errors";
import { type Loan, type LoanReconciliationInput, getLoan, reconcileLoan, removeLoanReconciliation } from "../api/loans";
import { useCan } from "../auth/permissions";
import { TableRowIconButton } from "./TableRowIconButton";

interface Props {
  loan: Loan;
  accounts: Account[];
  /** The Loan after a reconciliation was recorded or removed. */
  onChanged: (loan: Loan) => void;
}

const money = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

function formatMoney(value: string): string {
  const n = Number(value);
  return Number.isFinite(n) ? money.format(n) : value;
}

/** A Loan's reconciliations (#383): list, record one from a lender statement, remove the latest. */
export function LoanReconciliationsSection({ loan, accounts, onChanged }: Props) {
  const canManage = useCan()("loans:manage");
  const [reconciledOn, setReconciledOn] = useState("");
  const [lenderBalance, setLenderBalance] = useState("");
  const [adjustmentAccountId, setAdjustmentAccountId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const rows = loan.reconciliations;
  // Never the opening one, nor a paid-out Loan's closing one (#388: Pay out has no undo).
  const last = rows[rows.length - 1];
  const latest = rows.length > 1 && last.reconciled_on !== loan.payout_date ? last : null;
  const otherAccounts = accounts.filter(
    (a) => a.is_active && a.id !== loan.liability_account_id && a.id !== loan.interest_account_id,
  );

  async function run(action: () => Promise<Loan>) {
    setBusy(true);
    setError(null);
    try {
      onChanged(await action());
      return true;
    } catch (err) {
      setError(errorText(err, "Could not change the Loan's reconciliations"));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    const input: LoanReconciliationInput = { reconciled_on: reconciledOn, lender_balance: lenderBalance.trim() };
    if (adjustmentAccountId) input.adjustment_account_id = Number(adjustmentAccountId);
    if (await run(() => reconcileLoan(loan.id, input))) {
      setReconciledOn("");
      setLenderBalance("");
      setAdjustmentAccountId("");
    }
  }

  async function remove(id: number, date: string) {
    const ok = window.confirm(
      `Remove the Loan reconciliation of ${date}? Its adjustment is deleted and activity on or before ${date} ` +
        "can change again.",
    );
    if (!ok) return;
    await run(async () => {
      await removeLoanReconciliation(loan.id, id);
      return getLoan(loan.id);
    });
  }

  return (
    <section className="loan-reconciliations" aria-labelledby="loan-reconciliations-title">
      <h3 id="loan-reconciliations-title">Reconciliations</h3>
      <table className="journal-table" aria-label="Loan reconciliations">
        <thead>
          <tr>
            <th>Date</th>
            <th>Lender balance</th>
            <th>Adjustment</th>
            <th>Adjustment account</th>
            {canManage && <th>Actions</th>}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={r.id}>
              <td>
                {r.reconciled_on}
                {i === 0 && <span className="muted"> Opening</span>}
              </td>
              <td>{formatMoney(r.lender_balance)}</td>
              <td>{formatMoney(r.adjustment_amount)}</td>
              <td>{r.adjustment_account_name ?? "—"}</td>
              {canManage && (
                <td>
                  {r === latest && (
                    <TableRowIconButton
                      aria-label={`Remove reconciliation ${r.reconciled_on}`}
                      title="Remove the latest reconciliation"
                      disabled={busy}
                      onClick={() => void remove(r.id, r.reconciled_on)}
                    >
                      <Trash2 size={18} strokeWidth={2} aria-hidden />
                    </TableRowIconButton>
                  )}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
      {canManage && (
        <form className="loan-reconcile-form" onSubmit={(e) => void submit(e)}>
          <label>
            Statement date
            <input type="date" required value={reconciledOn} onChange={(e) => setReconciledOn(e.target.value)} />
          </label>
          <label>
            Lender balance
            <input
              inputMode="decimal"
              required
              value={lenderBalance}
              onChange={(e) => setLenderBalance(e.target.value)}
            />
          </label>
          <label>
            Adjustment account
            <select value={adjustmentAccountId} onChange={(e) => setAdjustmentAccountId(e.target.value)}>
              <option value="">{loan.interest_account_name} (interest expense)</option>
              {otherAccounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name}
                </option>
              ))}
            </select>
          </label>
          <button type="submit" disabled={busy}>
            Reconcile
          </button>
        </form>
      )}
      {error && <p className="error-text">{error}</p>}
    </section>
  );
}
