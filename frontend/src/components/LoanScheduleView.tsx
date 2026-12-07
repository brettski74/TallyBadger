import { useEffect, useState } from "react";

import { errorText } from "../api/errors";
import { getLoanSchedule, loanScheduleCsvUrl, type ActualRowKind, type LoanSchedule } from "../api/loans";
import { addMoney, formatMoney, negateMoney } from "./loanLabels";

const KIND_LABELS: Record<ActualRowKind, string> = {
  payment: "Payment",
  interest_charge: "Interest charge",
  reconciliation_adjustment: "Reconciliation adjustment",
  balance_transfer: "Balance transfer",
  prepayment_penalty: "Prepayment penalty",
  other: "Other",
};

/** A positive amount shown as such; the absolute value for a payment that lowers the balance owed. */
function paid(amount: string): string {
  return formatMoney(negateMoney(amount));
}

/**
 * A Loan's schedule view (#384): the posted activity up to today with the balance after each,
 * the interest not yet posted, then the projected Amortization schedule to maturity (styled
 * apart from the books), interest by calendar year and the balance at maturity.
 */
export function LoanScheduleView({ loanId }: { loanId: number }) {
  const [view, setView] = useState<LoanSchedule | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    setView(null);
    setError(null);
    getLoanSchedule(loanId).then(
      (v) => live && setView(v),
      (err) => live && setError(errorText(err, "Could not load the Loan's schedule")),
    );
    return () => {
      live = false;
    };
  }, [loanId]);

  if (error) {
    return (
      <p className="error" role="alert">
        {error}
      </p>
    );
  }
  if (!view) return <p className="muted">Loading schedule…</p>;

  const posted = view.actual_rows;
  const sequence = [...posted, ...view.projected_rows];
  /** The balance after row `i`, only when it is the last row for its date (posted and projected as one sequence). */
  const finalBalance = (i: number) =>
    i + 1 < sequence.length && sequence[i + 1].date === sequence[i].date ? null : (
      <strong>{formatMoney(sequence[i].balance)}</strong>
    );

  return (
    <section className="loan-schedule" aria-labelledby="loan-schedule-title">
      <div className="loan-schedule-header">
        <h3 id="loan-schedule-title">Schedule</h3>
        <a className="button-secondary" href={loanScheduleCsvUrl(loanId)} download>
          Export CSV
        </a>
      </div>
      <p className="loan-schedule-summary">
        <span>
          Interest not yet posted (to {view.as_of}): {formatMoney(view.unposted_interest)}
        </span>
        {" · "}
        <span>Balance at maturity: {formatMoney(view.balance_at_maturity)}</span>
      </p>
      <div className="loan-schedule-scroll">
        <table className="journal-table loan-schedule-table" aria-label="Loan schedule">
          <thead>
            <tr>
              <th>Date</th>
              <th>Type</th>
              <th>Description</th>
              <th>Change</th>
              <th>Payment</th>
              <th>Interest</th>
              <th>Balance</th>
            </tr>
          </thead>
          <tbody>
            {posted.map((r, i) => (
              <tr key={`posted-${r.entry_id}`} className="loan-schedule-posted">
                <td>{r.date}</td>
                <td>{KIND_LABELS[r.kind]}</td>
                <td>{r.description}</td>
                <td>{formatMoney(r.amount)}</td>
                <td>{r.kind === "payment" ? paid(r.amount) : ""}</td>
                <td>{r.kind === "interest_charge" ? formatMoney(r.amount) : ""}</td>
                <td>{finalBalance(i)}</td>
              </tr>
            ))}
            {view.projected_rows.map((r, i) => (
              <tr key={`projected-${r.kind}-${r.date}`} className="loan-schedule-projected">
                <td>{r.date}</td>
                <td>{r.kind === "interest_adjustment" ? "Projected interest adjustment" : "Projected"}</td>
                <td />
                <td />
                <td>{formatMoney(r.payment)}</td>
                <td>{formatMoney(r.interest)}</td>
                <td>{finalBalance(posted.length + i)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <h4 id="loan-schedule-years-title">Interest by calendar year</h4>
      <p className="muted">Total interest for each calendar year. Projected is the expected total for the year: posted plus not yet posted.</p>
      <table className="journal-table loan-schedule-years" aria-labelledby="loan-schedule-years-title">
        <thead>
          <tr>
            <th>Year</th>
            <th>Posted</th>
            <th>Unposted</th>
            <th>Projected</th>
          </tr>
        </thead>
        <tbody>
          {view.interest_by_year.map((y) => (
            <tr key={y.year}>
              <td>{y.year}</td>
              <td>{formatMoney(y.posted_interest)}</td>
              <td>{formatMoney(y.projected_interest)}</td>
              <td className="loan-schedule-projected">{formatMoney(addMoney(y.posted_interest, y.projected_interest))}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
