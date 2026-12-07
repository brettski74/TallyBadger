interface Props {
  /** Also covers setting a renewal up as a new Loan (the New Loan dialog). */
  forNewLoan?: boolean;
}

/** A collapsed how-to for recording a renewal, including rolling another balance (a HELOC) into it (#378). */
export function LoanRenewalGuide({ forNewLoan = false }: Props) {
  return (
    <details className="loan-advanced loan-renewal-guide">
      <summary>How to record a renewal</summary>
      <h4>A normal renewal</h4>
      <ol>
        <li>Post the mortgage payments up to the renewal date.</li>
        <li>
          Renew the Loan with the lender's balance at the renewal date, from the renewal documents. The Loan charges
          its own interest up to that date first; whatever small difference remains goes to the closing adjustment
          account (interest expense by default).
        </li>
        <li>
          If the balance after the first payment doesn't match the lender's, the interest may run from the day before
          the date on the documents: see the Start date help.
        </li>
      </ol>
      <h4>Rolling another balance into the renewal (for example a HELOC)</h4>
      <ol>
        <li>
          Bring the other account up to date first: record its interest up to the renewal date from its statement,
          so its balance is what the lender rolled in.
        </li>
        <li>
          Before renewing, post a journal entry dated the renewal date that debits the other account its whole
          balance and credits the mortgage's liability account. It must come first: renewing locks the mortgage
          account on and before the renewal date.
        </li>
        <li>
          Renew with the lender's new balance. Only a small difference should remain, going to interest expense; a
          large one means something wasn't rolled in or brought up to date.
        </li>
        <li>Check the other account is now at zero.</li>
      </ol>
      <p className="muted">
        Example: a mortgage owing 650,000 and a HELOC owing 50,000 are renewed together. After the transfer the
        mortgage account owes 700,000, so a lender balance of 700,012.34 leaves a 12.34 adjustment.
      </p>
      {forNewLoan && (
        <>
          <h4>Setting up a renewal as a new Loan</h4>
          <p>
            Post the transfer on the start date before creating the Loan, and choose the interest expense account if
            it asks which account absorbs a small opening difference.
          </p>
        </>
      )}
    </details>
  );
}
