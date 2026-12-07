# Loan interest is charged separately, from actual balances

Loan payments are posted whole (Dr the Loan's liability account, Cr cash), the way the bank statement shows them, and interest is posted as separate **Interest charges** (Dr interest expense, Cr the Loan account) that the Loan computes from the account's actual balance history and owns. We chose this over splitting each payment into interest and principal lines by matching it to a pre-generated amortization schedule because late, missed, double-up and lump-sum payments then need no special cases, import rules only have to send a payment to the Loan's account, and interest accrual at any date (e.g. year-end) is just another Interest charge with nothing to reverse.

## Consequences

- Each Loan owns its liability account exclusively; its balance is the Loan balance.
- Interest charges are recomputed when earlier activity on the Loan account changes, except on or before the latest **Loan reconciliation**, which freezes them.
- The **Amortization schedule** is a projection from the latest actual balance, never the source of posted amounts.
