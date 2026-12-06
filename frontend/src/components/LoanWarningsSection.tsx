import { useState } from "react";

import { errorText } from "../api/errors";
import { type Loan, type LoanWarningKind, acknowledgeLoanWarning } from "../api/loans";
import { useCan } from "../auth/permissions";

interface Props {
  loan: Loan;
  /** The Loan after a warning was acknowledged. */
  onChanged: (loan: Loan) => void;
}

const KIND_LABELS: Record<LoanWarningKind, string> = {
  missed_payment: "Missed payment",
  short_payment: "Short payment",
  prepayment: "Prepayment",
  payment_below_interest: "Payment below interest",
  matured_with_balance: "Matured with a balance",
};

/** A Loan's live warnings (#386), oldest first; Acknowledge (with `loans:manage`) stops one counting. */
export function LoanWarningsSection({ loan, onChanged }: Props) {
  const canManage = useCan()("loans:manage");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Older fixtures and payloads may lack warnings: treat them as none.
  const warnings = [...(loan.warnings ?? [])].sort((a, b) => a.date.localeCompare(b.date));

  async function acknowledge(key: string) {
    setBusy(key);
    setError(null);
    try {
      onChanged(await acknowledgeLoanWarning(loan.id, key));
    } catch (err) {
      setError(errorText(err, "Could not acknowledge the warning"));
    } finally {
      setBusy(null);
    }
  }

  return (
    <section className="loan-warnings" aria-labelledby="loan-warnings-title">
      <h3 id="loan-warnings-title">Warnings</h3>
      {warnings.length === 0 ? (
        <p className="muted">No warnings.</p>
      ) : (
        <table className="journal-table" aria-label="Loan warnings">
          <thead>
            <tr>
              <th>Date</th>
              <th>Warning</th>
              <th>Details</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {warnings.map((w) => (
              <tr key={w.key} className={w.acknowledged ? "loan-warning-acknowledged" : undefined}>
                <td>{w.date}</td>
                <td>
                  {KIND_LABELS[w.kind]}
                  {w.information && <span className="muted"> (Information)</span>}
                </td>
                <td>{w.message}</td>
                <td>
                  {w.acknowledged ? (
                    <span className="muted">Acknowledged{w.acknowledged_by ? ` by ${w.acknowledged_by}` : ""}</span>
                  ) : canManage ? (
                    <button
                      type="button"
                      className="button-secondary"
                      aria-label={`Acknowledge ${w.key}`}
                      disabled={busy != null}
                      onClick={() => void acknowledge(w.key)}
                    >
                      Acknowledge
                    </button>
                  ) : (
                    "Open"
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {error && <p className="error-text">{error}</p>}
    </section>
  );
}
