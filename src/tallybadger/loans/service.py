"""Loans (#378, ADR-0007): create, list and read Loans; preview their Amortization schedule.

``LoanService`` sits beside ``LedgerService`` and posts journal entries through it, so the
Loan logic stays out of the ledger. The ``LedgerService`` handed in already acts as the
request's Actor; ``on_connection(conn)`` binds both services to the caller's transaction (the
posting hook, #381, runs that way on the journal write's connection).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import date
from decimal import Decimal
from typing import Any, Self

from psycopg import errors
from psycopg.rows import dict_row

from tallybadger.audit import ActsAs, audit_columns_sql
from tallybadger.ledger.models import JournalEntryWrite, JournalLineIn
from tallybadger.ledger.service import (
    LedgerConflictError,
    LedgerNotFoundError,
    LedgerService,
    LedgerValidationError,
)
from tallybadger.loans.calc import project_schedule, standard_payment, to_cents
from tallybadger.loans.models import (
    LoanChangeOut, LoanCreate, LoanListOut, LoanOut, LoanPreviewOut, LoanReconciliationOut, LoanStatus,
    LoanTermsIn, ScheduleRowOut,
)

# Advisory-lock key base: one lock per Loan for operations that post or recompute (#381 on).
LOAN_LOCK_BASE = 0x10A_0000_0000


class LoanOpeningDifferenceError(LedgerValidationError):
    """The liability account's balance at the start date differs from the opening balance and no account absorbs it."""

    def __init__(self, message: str, *, account_balance: Decimal, opening_balance: Decimal) -> None:
        super().__init__(message)
        self.account_balance = account_balance
        self.opening_balance = opening_balance
        self.difference = opening_balance - account_balance


def _status_sql(today_param: str = "%(today)s") -> str:
    return f"""
        CASE WHEN l.payout_date IS NOT NULL THEN 'paid_out'
             WHEN l.maturity_date < {today_param} THEN 'matured'
             ELSE 'active' END
    """


_LOAN_SELECT = f"""
    SELECT l.id, l.name, l.lender_party_id, p.name AS lender_name,
           l.liability_account_id, la.name AS liability_account_name,
           l.interest_account_id, ia.name AS interest_account_name,
           l.start_date, l.advance_date, l.original_principal, l.interest_adjustment_date,
           l.interest_adjustment_mode, l.maturity_date, l.amortization_months, l.compounding,
           l.payment_frequency, l.first_payment_date, l.second_payment_day, l.rate_change_policy,
           l.grace_days, l.predecessor_loan_id, l.payout_date, {audit_columns_sql("l")},
           {_status_sql()} AS status,
           (SELECT c.annual_rate FROM loan_changes c
             WHERE c.loan_id = l.id AND c.annual_rate IS NOT NULL
               AND c.effective_date <= GREATEST(%(today)s, l.start_date)
             ORDER BY c.effective_date DESC LIMIT 1) AS current_rate,
           (SELECT c.payment FROM loan_changes c
             WHERE c.loan_id = l.id AND c.payment IS NOT NULL
               AND c.effective_date <= GREATEST(%(today)s, l.start_date)
             ORDER BY c.effective_date DESC LIMIT 1) AS current_payment,
           COALESCE(-(SELECT SUM(jl.amount) FROM journal_lines jl
                       JOIN journal_entries je ON je.id = jl.entry_id
                      WHERE jl.account_id = l.liability_account_id
                        AND je.entry_date <= LEAST(%(today)s, COALESCE(l.payout_date, l.maturity_date))),
                    0) AS current_balance
    FROM loans l
    JOIN parties p ON p.id = l.lender_party_id
    JOIN accounts la ON la.id = l.liability_account_id
    JOIN accounts ia ON ia.id = l.interest_account_id
"""


class LoanService(ActsAs):
    def __init__(
        self,
        ledger: LedgerService,
        connection_factory: Callable[[], AbstractContextManager],
        today: Callable[[], date] = date.today,
    ) -> None:
        self._ledger = ledger
        self._connection_factory = connection_factory
        self._today = today

    def on_connection(self, conn: Any) -> Self:
        """A copy whose Loan and ledger work all happen on ``conn``, inside the caller's transaction."""
        bound = super().on_connection(conn)
        bound._ledger = self._ledger.on_connection(conn)
        return bound

    # --- reads -----------------------------------------------------------------------------

    def preview(self, terms: LoanTermsIn) -> LoanPreviewOut:
        """The standard payment and the projected schedule from the start date; writes nothing."""
        standard = standard_payment(
            terms.opening_balance, terms.annual_rate, terms.compounding, terms.payment_frequency,
            terms.amortization_months,
        )
        payment = terms.payment if terms.payment is not None else standard
        projection = project_schedule(
            terms.calc_terms(), from_date=terms.start_date, balance=terms.opening_balance,
            annual_rate=terms.annual_rate, payment=payment,
        )
        return LoanPreviewOut(
            standard_payment=standard,
            payment=payment,
            rows=[ScheduleRowOut.model_validate(row, from_attributes=True) for row in projection.rows],
            balance_at_maturity=projection.balance_at_maturity,
        )

    def list_loans(self, status: LoanStatus | None = None) -> LoanListOut:
        """Loans with ``status`` (any when None), by name."""
        return LoanListOut(loans=self._select(status=status))

    def get(self, loan_id: int) -> LoanOut:
        loans = self._select(loan_id=loan_id)
        if not loans:
            raise LedgerNotFoundError(f"loan {loan_id} not found")
        return loans[0]

    def _select(self, *, loan_id: int | None = None, status: LoanStatus | None = None) -> list[LoanOut]:
        params: dict[str, Any] = {"today": self._today(), "loan_id": loan_id, "status": status}
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    f"""
                    SELECT * FROM ({_LOAN_SELECT}) loan
                    WHERE (%(loan_id)s::bigint IS NULL OR loan.id = %(loan_id)s)
                      AND (%(status)s::text IS NULL OR loan.status = %(status)s)
                    ORDER BY loan.name, loan.id
                    """,
                    params,
                )
                rows = cur.fetchall()
                ids = [row["id"] for row in rows]
                cur.execute(
                    f"""
                    SELECT loan_id, id, effective_date, annual_rate, payment, {audit_columns_sql()}
                    FROM loan_changes WHERE loan_id = ANY(%s) ORDER BY effective_date, id
                    """,
                    (ids,),
                )
                changes = cur.fetchall()
                cur.execute(
                    f"""
                    SELECT r.loan_id, r.id, r.reconciled_on, r.lender_balance, r.adjustment_amount,
                           r.adjustment_account_id, a.name AS adjustment_account_name,
                           r.adjustment_entry_id, {audit_columns_sql("r")}
                    FROM loan_reconciliations r
                    LEFT JOIN accounts a ON a.id = r.adjustment_account_id
                    WHERE r.loan_id = ANY(%s) ORDER BY r.reconciled_on, r.id
                    """,
                    (ids,),
                )
                reconciliations = cur.fetchall()
        return [
            LoanOut.model_validate({
                **row,
                "changes": [LoanChangeOut.model_validate(c) for c in changes if c["loan_id"] == row["id"]],
                "reconciliations": [
                    LoanReconciliationOut.model_validate(r) for r in reconciliations if r["loan_id"] == row["id"]
                ],
            })
            for row in rows
        ]

    # --- create ----------------------------------------------------------------------------

    def create(self, payload: LoanCreate) -> LoanOut:
        """Create a Loan with its opening change and opening Loan reconciliation, in one transaction.

        The advance is never posted. If the liability account's balance at the start date differs
        from the opening balance, ``adjustment_account_id`` must name the account that absorbs it
        (the opening reconciliation's adjustment entry); otherwise ``LoanOpeningDifferenceError``.
        """
        payment = payload.payment
        if payment is None:
            payment = standard_payment(
                payload.opening_balance, payload.annual_rate, payload.compounding,
                payload.payment_frequency, payload.amortization_months,
            )
        with self._transaction() as tx:
            loan_id = tx._insert_loan(payload, payment)
        return self.get(loan_id)

    @contextmanager
    def _transaction(self) -> Iterator[LoanService]:
        """One transaction: a copy of this service whose Loan and ledger writes all share it."""
        with self._connection_factory() as conn:
            with conn.transaction():
                yield self.on_connection(conn)

    def _insert_loan(self, payload: LoanCreate, payment: Decimal) -> int:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                self._check_parties_and_accounts(cur, payload)
                liability_name = self._account(cur, payload.liability_account_id)["name"]
                self._refuse_overlap(cur, payload, liability_name)
                try:
                    cur.execute(
                        """
                        INSERT INTO loans (
                          name, lender_party_id, liability_account_id, interest_account_id, start_date,
                          advance_date, original_principal, interest_adjustment_date,
                          interest_adjustment_mode, maturity_date, amortization_months, compounding,
                          payment_frequency, first_payment_date, second_payment_day,
                          rate_change_policy, grace_days
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING id
                        """,
                        (
                            payload.name, payload.lender_party_id, payload.liability_account_id,
                            payload.interest_account_id, payload.start_date, payload.advance_date,
                            payload.original_principal, payload.interest_adjustment_date,
                            payload.interest_adjustment_mode, payload.maturity_date,
                            payload.amortization_months, payload.compounding, payload.payment_frequency,
                            payload.first_payment_date, payload.second_payment_day,
                            payload.rate_change_policy, payload.grace_days,
                        ),
                    )
                except errors.ExclusionViolation as exc:
                    # A concurrent create won the account between our check and the insert.
                    raise LedgerConflictError(
                        f'liability account "{liability_name}" already belongs to another Loan '
                        f"between {payload.start_date} and {payload.maturity_date}"
                    ) from exc
                loan_id = cur.fetchone()["id"]
                cur.execute(
                    "INSERT INTO loan_changes (loan_id, effective_date, annual_rate, payment) VALUES (%s, %s, %s, %s)",
                    (loan_id, payload.start_date, payload.annual_rate, payment),
                )
                account_balance = self._balance_owed(cur, payload.liability_account_id, payload.start_date)
        adjustment = payload.opening_balance - account_balance
        entry_id = None
        if adjustment != 0:
            if payload.adjustment_account_id is None:
                raise LoanOpeningDifferenceError(
                    f'Loan "{payload.name}": liability account "{liability_name}" owes {account_balance} '
                    f"at {payload.start_date}, not the opening balance {payload.opening_balance}; "
                    f"name an account to absorb the difference of {adjustment}",
                    account_balance=account_balance, opening_balance=payload.opening_balance,
                )
            entry_id = self._ledger.create_entry(JournalEntryWrite(
                entry_date=payload.start_date,
                summary=f"Opening balance adjustment: {payload.name}"[:200],
                lines=[
                    JournalLineIn(account_id=payload.liability_account_id, amount=-adjustment),
                    JournalLineIn(account_id=payload.adjustment_account_id, amount=adjustment),
                ],
            )).id
        with self._connection_factory() as conn:
            conn.execute(
                """
                INSERT INTO loan_reconciliations (
                  loan_id, reconciled_on, lender_balance, adjustment_amount, adjustment_account_id,
                  adjustment_entry_id
                ) VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    loan_id, payload.start_date, payload.opening_balance, adjustment,
                    payload.adjustment_account_id if entry_id is not None else None, entry_id,
                ),
            )
        return loan_id

    @staticmethod
    def _account(cur, account_id: int) -> dict:
        cur.execute("SELECT id, name, type, is_active FROM accounts WHERE id = %s", (account_id,))
        row = cur.fetchone()
        if row is None:
            raise LedgerValidationError(f"account {account_id} not found")
        return row

    def _check_parties_and_accounts(self, cur, payload: LoanCreate) -> None:
        cur.execute("SELECT name, is_active FROM parties WHERE id = %s", (payload.lender_party_id,))
        lender = cur.fetchone()
        if lender is None:
            raise LedgerValidationError(f"lender party {payload.lender_party_id} not found")
        if not lender["is_active"]:
            raise LedgerValidationError(f'lender "{lender["name"]}" is inactive')
        roles = [
            (payload.liability_account_id, "liability", "liability account"),
            (payload.interest_account_id, "expense", "interest expense account"),
        ]
        for account_id, wanted, role in roles:
            account = self._account(cur, account_id)
            if account["type"] != wanted:
                raise LedgerValidationError(
                    f'{role} "{account["name"]}" is a {account["type"]} account, not a {wanted} account'
                )
            if not account["is_active"]:
                raise LedgerValidationError(f'{role} "{account["name"]}" is inactive')
        if payload.adjustment_account_id is not None:
            account = self._account(cur, payload.adjustment_account_id)
            if not account["is_active"]:
                raise LedgerValidationError(f'adjustment account "{account["name"]}" is inactive')
            if account["id"] == payload.liability_account_id:
                raise LedgerValidationError(
                    f'adjustment account "{account["name"]}" can\'t be the Loan\'s own liability account'
                )

    @staticmethod
    def _refuse_overlap(cur, payload: LoanCreate, liability_name: str) -> None:
        cur.execute(
            """
            SELECT name, start_date, COALESCE(payout_date, maturity_date) AS end_date
            FROM loans
            WHERE liability_account_id = %s
              AND daterange(start_date, COALESCE(payout_date, maturity_date), '(]')
                  && daterange(%s, %s, '(]')
            ORDER BY start_date LIMIT 1
            """,
            (payload.liability_account_id, payload.start_date, payload.maturity_date),
        )
        other = cur.fetchone()
        if other is not None:
            raise LedgerConflictError(
                f'liability account "{liability_name}" belongs to Loan "{other["name"]}" '
                f"from {other['start_date']} to {other['end_date']}, which overlaps "
                f"{payload.start_date} to {payload.maturity_date}"
            )

    @staticmethod
    def _balance_owed(cur, account_id: int, on: date) -> Decimal:
        """What a liability account says is owed at the end of ``on`` (credits positive)."""
        cur.execute(
            """
            SELECT COALESCE(-SUM(jl.amount), 0) AS owed
            FROM journal_lines jl JOIN journal_entries je ON je.id = jl.entry_id
            WHERE jl.account_id = %s AND je.entry_date <= %s
            """,
            (account_id, on),
        )
        return to_cents(Decimal(cur.fetchone()["owed"]))

