"""Loans (#378, ADR-0007): create, list and read Loans; preview their Amortization schedule.

``LoanService`` sits beside ``LedgerService`` and posts journal entries through it, so the
Loan logic stays out of the ledger. The ``LedgerService`` handed in already acts as the
request's Actor; ``on_connection(conn)`` binds both services to the caller's transaction (the
posting hook, #381, runs that way on the journal write's connection).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Self

from psycopg import errors
from psycopg.rows import dict_row
from pydantic import ValidationError

from tallybadger.audit import ActsAs, audit_columns_sql
from tallybadger.ledger.models import AccountCreate, JournalEntryWrite, JournalLineIn
from tallybadger.ledger.service import (
    LedgerConflictError,
    LedgerNotFoundError,
    LedgerService,
    LedgerValidationError,
)
from tallybadger.loans.calc import (
    LoanChange,
    LoanTerms,
    Projection,
    charge_dates,
    interest_charges,
    project_schedule,
    standard_payment,
    to_cents,
    unposted_interest,
)
from tallybadger.loans.models import (
    ActualRowOut, LoanChangeCreate, LoanChangeOut, LoanCreate, LoanListOut, LoanOut, LoanPatch, LoanPayoutIn,
    FirstPaymentCheckOut, FirstPaymentSuggestionOut, LoanPreviewOut, LoanReconciliationCreate,
    LoanReconciliationOut, LoanRenew, LoanScheduleOut, LoanStatus, LoanPreviewIn, LoanTermsIn, ScheduleRowOut, YearInterestOut,
)
from tallybadger.loans.models import LoanWarningOut
from tallybadger.loans.warnings import LoanWarning, loan_warnings, parse_warning_key, warning_key

# Advisory-lock key base: one lock per Loan for operations that post or recompute (#381 on).
# Taken with pg_advisory_xact_lock (blocking, released at commit); Loans in ascending id order.
LOAN_LOCK_BASE = 0x10A_0000_0000


class LoanOpeningDifferenceError(LedgerValidationError):
    """The liability account's balance at the start date differs from the opening balance and no account absorbs it."""

    def __init__(self, message: str, *, account_balance: Decimal, opening_balance: Decimal) -> None:
        super().__init__(message)
        self.account_balance = account_balance
        self.opening_balance = opening_balance
        self.difference = opening_balance - account_balance


class LoanPayoutBalanceError(LedgerValidationError):
    """Closing a Loan to zero at its payout would leave a balance and no account absorbs it (#388)."""

    def __init__(self, message: str, *, remaining_balance: Decimal) -> None:
        super().__init__(message)
        self.remaining_balance = remaining_balance


def _status_sql(today_param: str = "%(today)s") -> str:
    return f"""
        CASE WHEN l.payout_date IS NOT NULL THEN 'paid_out'
             WHEN l.maturity_date < {today_param}
               OR EXISTS (SELECT 1 FROM loans rn WHERE rn.predecessor_loan_id = l.id) THEN 'matured'
             ELSE 'active' END
    """


_LOAN_SELECT = f"""
    SELECT l.id, l.name, l.lender_party_id, p.name AS lender_name,
           l.liability_account_id, la.name AS liability_account_name,
           l.interest_account_id, ia.name AS interest_account_name,
           l.start_date, l.advance_date, l.original_principal, l.interest_adjustment_date,
           l.interest_adjustment_mode, l.maturity_date, l.amortization_months, l.compounding,
           l.odd_days_method, l.payment_frequency, l.first_payment_date, l.second_payment_day, l.rate_change_policy,
           l.grace_days, l.predecessor_loan_id, pl.name AS predecessor_loan_name,
           rn.id AS renewal_loan_id, rn.name AS renewal_loan_name, l.payout_date, {audit_columns_sql("l")},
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
    LEFT JOIN loans pl ON pl.id = l.predecessor_loan_id
    LEFT JOIN loans rn ON rn.predecessor_loan_id = l.id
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

    def preview(self, terms: LoanPreviewIn) -> LoanPreviewOut:
        """The standard payment and the projected schedule from the start date; writes nothing.

        With the lender's balance after the first payment, the preview also checks the terms
        against it and suggests a start date a day either side, or the other odd-days method,
        that would reproduce it (lenders' documents often date a renewal a day after the date
        its interest runs from).
        """
        standard, payment, projection = _projection_of(terms)
        check = None
        if terms.first_payment_balance is not None:
            check = _first_payment_check(terms, _balance_after_first_payment(projection), terms.first_payment_balance)
        return LoanPreviewOut(
            standard_payment=standard,
            payment=payment,
            first_payment_check=check,
            rows=[ScheduleRowOut.model_validate(row, from_attributes=True) for row in projection.rows],
            balance_at_maturity=projection.balance_at_maturity,
        )

    def list_loans(self, status: LoanStatus | None = None) -> LoanListOut:
        """Loans with ``status`` (any when None), by name, and how many Loans of any status have unacknowledged warnings."""
        loans = self._select()
        return LoanListOut(
            loans=[loan for loan in loans if status is None or loan.status == status],
            loans_with_warnings=sum(1 for loan in loans if loan.warning_count),
        )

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
        loans = [
            LoanOut.model_validate({
                **row,
                "changes": [LoanChangeOut.model_validate(c) for c in changes if c["loan_id"] == row["id"]],
                "reconciliations": [
                    LoanReconciliationOut.model_validate(r) for r in reconciliations if r["loan_id"] == row["id"]
                ],
            })
            for row in rows
        ]
        return self._with_warnings(loans)

    # --- warnings (#386) ---------------------------------------------------------------------

    def _with_warnings(self, loans: list[LoanOut]) -> list[LoanOut]:
        """``loans`` with their live warnings, each marked acknowledged or not, and the unacknowledged count."""
        if not loans:
            return loans
        ids = [loan.id for loan in loans]
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT loan_id, warning_kind, warning_date, created_by, created_at
                    FROM loan_warning_acknowledgements WHERE loan_id = ANY(%s)
                    """,
                    (ids,),
                )
                acks = {(r["loan_id"], warning_key(r["warning_kind"], r["warning_date"])): r for r in cur.fetchall()}
        result = []
        for loan in loans:
            warnings = []
            for warning in self._live_warnings(loan, renewed=loan.renewal_loan_id is not None):
                ack = acks.get((loan.id, warning.key))
                warnings.append(LoanWarningOut(
                    key=warning.key, kind=warning.kind, date=warning.date, message=warning.message,
                    information=warning.information, acknowledged=ack is not None,
                    acknowledged_by=ack["created_by"] if ack else None,
                    acknowledged_at=ack["created_at"] if ack else None,
                ))
            result.append(loan.model_copy(update={
                "warnings": warnings, "warning_count": sum(1 for w in warnings if not w.acknowledged),
            }))
        return result

    def _live_warnings(self, loan: LoanOut, *, renewed: bool) -> list[LoanWarning]:
        """The Loan's warnings today, from its schedule view (payments to today, the projection, balance at maturity).

        ``renewed``: a Renewal names this Loan as its predecessor (#387), which settles a maturity.
        """
        view = self.schedule(loan.id)
        return loan_warnings(
            loan.calc_terms(),
            today=self._today(),
            grace_days=loan.grace_days,
            changes=[LoanChange(c.effective_date, c.annual_rate, c.payment) for c in loan.changes],
            payments=[(row.date, -row.amount) for row in view.actual_rows if row.kind == "payment"],
            charges=[(row.date, row.amount) for row in view.actual_rows if row.kind == "interest_charge"],
            projected=view.projected_rows,
            balance_at_maturity=view.balance_at_maturity,
            payout_date=loan.payout_date,
            renewed=renewed,
        )

    def acknowledge_warning(self, loan_id: int, key: str) -> LoanOut:
        """Acknowledge one of the Loan's live warnings by key; it stays listed but stops counting.

        Acknowledging again is harmless. A key that isn't one of the Loan's warnings today is
        refused (404), a malformed one 422.
        """
        try:
            kind, on = parse_warning_key(key)
        except ValueError as exc:
            raise LedgerValidationError(str(exc)) from exc
        loan = self.get(loan_id)
        if key not in {w.key for w in loan.warnings}:
            raise LedgerNotFoundError(f'Loan "{loan.name}" has no warning {key} to acknowledge')
        with self._transaction() as tx:
            with tx._connection_factory() as conn:
                conn.execute(
                    """
                    INSERT INTO loan_warning_acknowledgements (loan_id, warning_kind, warning_date)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (loan_id, warning_kind, warning_date) DO NOTHING
                    """,
                    (loan_id, kind, on),
                )
        return self.get(loan_id)

    def schedule(self, loan_id: int) -> LoanScheduleOut:
        """The Loan's schedule view: actual rows to ``as_of``, unposted interest, then the projection.

        ``as_of`` is today, kept within the Loan (its start date to its payout or maturity date).
        The projection starts at ``as_of`` from the balance owed plus the interest built up and not
        yet posted, so each year's projected interest includes the unposted interest.
        """
        loan = self._charge_basis(loan_id)
        terms = _calc_terms(loan)
        as_of = max(loan["start_date"], min(self._today(), loan["end_date"]))
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                balance = self._balance_owed(cur, loan["liability_account_id"], loan["start_date"] - timedelta(days=1))
                cur.execute(
                    """
                    SELECT je.id, je.entry_date, je.summary, je.loan_entry_kind, -SUM(jl.amount) AS owed
                    FROM journal_lines jl JOIN journal_entries je ON je.id = jl.entry_id
                    WHERE jl.account_id = %s AND je.entry_date BETWEEN %s AND %s
                    GROUP BY je.id
                    ORDER BY je.entry_date, (je.loan_entry_kind IS DISTINCT FROM 'interest_charge'), je.id
                    """,
                    (loan["liability_account_id"], loan["start_date"], as_of),
                )
                entries = cur.fetchall()
                cur.execute(
                    """
                    SELECT effective_date, annual_rate, payment FROM loan_changes
                    WHERE loan_id = %s ORDER BY effective_date
                    """,
                    (loan_id,),
                )
                changes = cur.fetchall()
        opening = balance
        actual: list[ActualRowOut] = []
        for entry in entries:
            amount = to_cents(Decimal(entry["owed"]))
            balance += amount
            kind = entry["loan_entry_kind"] or ("payment" if amount < 0 else "other")
            actual.append(ActualRowOut(
                date=entry["entry_date"], kind=kind, entry_id=entry["id"], description=entry["summary"],
                amount=amount, balance=balance,
            ))

        rates = [(c["effective_date"], Decimal(c["annual_rate"])) for c in changes if c["annual_rate"] is not None]
        last_charge = max((r.date for r in actual if r.kind == "interest_charge"), default=None)
        reconciled = loan["reconciled_on"] if loan["reconciled_on"] <= as_of else None
        since = max(d for d in (loan["start_date"], reconciled, last_charge) if d is not None)
        unposted = unposted_interest(
            terms, since=since, rates=rates, on=as_of,
            balance=next((r.balance for r in reversed(actual) if r.date <= since), opening),
            activity=[(r.date, r.amount) for r in actual if r.date > since],
        )
        owed_now = balance + unposted

        projection = None
        if loan["payout_date"] is None and as_of < loan["maturity_date"]:
            projection = self._projection(terms, as_of=as_of, balance=owed_now, changes=changes)
        projected = projection.rows if projection else []

        years: dict[int, list[Decimal]] = {}
        for row in actual:
            if row.kind == "interest_charge":
                years.setdefault(row.date.year, [Decimal("0.00"), Decimal("0.00")])[0] += row.amount
        if unposted:
            years.setdefault(as_of.year, [Decimal("0.00"), Decimal("0.00")])[1] += unposted
        for row in projected:
            years.setdefault(row.date.year, [Decimal("0.00"), Decimal("0.00")])[1] += row.interest
        return LoanScheduleOut(
            loan_id=loan_id,
            as_of=as_of,
            actual_rows=actual,
            unposted_interest=unposted,
            projected_rows=[ScheduleRowOut.model_validate(row, from_attributes=True) for row in projected],
            interest_by_year=[
                YearInterestOut(year=year, posted_interest=posted, projected_interest=forecast)
                for year, (posted, forecast) in sorted(years.items())
            ],
            balance_at_maturity=projection.balance_at_maturity if projection else owed_now,
        )

    @staticmethod
    def _projection(terms: LoanTerms, *, as_of: date, balance: Decimal, changes: list[dict]) -> Projection:
        """The projected Amortization schedule from ``as_of``, applying known future changes (#385).

        Starts at the rate and payment in effect at ``as_of``. Stored changes are already resolved:
        a ``recalculated`` rate change was stored with its derived payment, so a NULL payment means
        the payment in effect carries on (``held``).
        """
        def latest(field: str) -> Decimal:
            return Decimal([c[field] for c in changes if c[field] is not None and c["effective_date"] <= as_of][-1])

        return project_schedule(
            terms, from_date=as_of, balance=balance, annual_rate=latest("annual_rate"), payment=latest("payment"),
            changes=[LoanChange(c["effective_date"], c["annual_rate"], c["payment"]) for c in changes],
            policy="held",
        )

    # --- create ----------------------------------------------------------------------------

    def create(self, payload: LoanCreate) -> LoanOut:
        """Create a Loan with its opening change and opening Loan reconciliation, in one transaction.

        The advance is never posted. If the liability account's balance at the start date differs
        from the opening balance, ``adjustment_account_id`` must name the account that absorbs it
        (the opening reconciliation's adjustment entry); otherwise ``LoanOpeningDifferenceError``.
        """
        with self._transaction() as tx:
            loan_id = tx._insert_loan(payload)
        return self.get(loan_id)

    @contextmanager
    def _transaction(self) -> Iterator[LoanService]:
        """One transaction: a copy of this service whose Loan and ledger writes all share it."""
        with self._connection_factory() as conn:
            with conn.transaction():
                yield self.on_connection(conn)

    def _insert_loan(
        self, payload: LoanCreate, *, predecessor_loan_id: int | None = None, transfer_from: int | None = None,
        inherited: dict[str, int] | None = None,
    ) -> int:
        """Insert the Loan, its opening change and its opening reconciliation; returns its id.

        ``transfer_from`` (Renew onto a new account, #387) names the maturing Loan's account:
        the opening balance moves from it in a ``balance_transfer`` the new Loan owns, dated the
        start date, before the opening balance is checked. ``inherited`` (Renew) maps the lender
        and account fields to the maturing Loan's ids, which carry over without a fresh check.
        """
        payment = payload.payment
        if payment is None:
            payment = standard_payment(
                payload.opening_balance, payload.annual_rate, payload.compounding,
                payload.payment_frequency, payload.amortization_months,
            )
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                self._check_parties_and_accounts(cur, payload, existing=inherited)
                liability_name = self._account(cur, payload.liability_account_id, payload.name)["name"]
                self._refuse_overlap(cur, payload, liability_name)
                try:
                    cur.execute(
                        """
                        INSERT INTO loans (
                          name, lender_party_id, liability_account_id, interest_account_id, start_date,
                          advance_date, original_principal, interest_adjustment_date,
                          interest_adjustment_mode, maturity_date, amortization_months, compounding,
                          odd_days_method, payment_frequency, first_payment_date, second_payment_day,
                          rate_change_policy, grace_days, predecessor_loan_id
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING id
                        """,
                        (
                            payload.name, payload.lender_party_id, payload.liability_account_id,
                            payload.interest_account_id, payload.start_date, payload.advance_date,
                            payload.original_principal, payload.interest_adjustment_date,
                            payload.interest_adjustment_mode, payload.maturity_date,
                            payload.amortization_months, payload.compounding, payload.odd_days_method,
                            payload.payment_frequency,
                            payload.first_payment_date, payload.second_payment_day,
                            payload.rate_change_policy, payload.grace_days, predecessor_loan_id,
                        ),
                    )
                except errors.ExclusionViolation as exc:
                    # A concurrent create won the account between our check and the insert.
                    raise LedgerConflictError(
                        f'Loan "{payload.name}": liability account "{liability_name}" already belongs to another Loan '
                        f"between {payload.start_date} and {payload.maturity_date}"
                    ) from exc
                loan_id = cur.fetchone()["id"]
                cur.execute(
                    "INSERT INTO loan_changes (loan_id, effective_date, annual_rate, payment) VALUES (%s, %s, %s, %s)",
                    (loan_id, payload.start_date, payload.annual_rate, payment),
                )
        if transfer_from is not None:
            self._ledger.create_loan_entry(JournalEntryWrite(
                entry_date=payload.start_date,
                summary=f"Balance transfer: {payload.name}"[:200],
                lines=[
                    JournalLineIn(account_id=transfer_from, amount=payload.opening_balance),
                    JournalLineIn(account_id=payload.liability_account_id, amount=-payload.opening_balance),
                ],
            ), loan_id=loan_id, kind="balance_transfer")
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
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
            entry_id = self._ledger.create_loan_entry(JournalEntryWrite(
                entry_date=payload.start_date,
                summary=f"Opening balance adjustment: {payload.name}"[:200],
                lines=[
                    JournalLineIn(account_id=payload.liability_account_id, amount=-adjustment),
                    JournalLineIn(account_id=payload.adjustment_account_id, amount=adjustment),
                ],
            ), loan_id=loan_id, kind="reconciliation_adjustment")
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
    def _account(cur, account_id: int, loan_name: str) -> dict:
        cur.execute("SELECT id, name, type, is_active FROM accounts WHERE id = %s", (account_id,))
        row = cur.fetchone()
        if row is None:
            raise LedgerValidationError(f'Loan "{loan_name}": account {account_id} not found')
        return row

    def _check_parties_and_accounts(self, cur, payload: LoanCreate, *, existing: dict[str, int] | None = None) -> None:
        """Check the lender and accounts ``payload`` names (STYLE "Inactive objects").

        Only references that are new are checked: a field whose id equals ``existing[field]``
        (the Loan's current or inherited id) keeps its association even if since deactivated.
        """
        existing = existing or {}
        name = payload.name
        if payload.lender_party_id != existing.get("lender_party_id"):
            cur.execute("SELECT name, is_active FROM parties WHERE id = %s", (payload.lender_party_id,))
            lender = cur.fetchone()
            if lender is None:
                raise LedgerValidationError(f'Loan "{name}": lender party {payload.lender_party_id} not found')
            if not lender["is_active"]:
                raise LedgerValidationError(f'Loan "{name}": lender "{lender["name"]}" is inactive')
        roles = [
            ("liability_account_id", "liability", "liability account"),
            ("interest_account_id", "expense", "interest expense account"),
        ]
        for field, wanted, role in roles:
            account_id = getattr(payload, field)
            if account_id == existing.get(field):
                continue
            account = self._account(cur, account_id, name)
            if account["type"] != wanted:
                raise LedgerValidationError(
                    f'Loan "{name}": {role} "{account["name"]}" is a {account["type"]} account, not a {wanted} account'
                )
            if not account["is_active"]:
                raise LedgerValidationError(f'Loan "{name}": {role} "{account["name"]}" is inactive')
        if payload.adjustment_account_id is not None:
            self._check_adjustment_account(cur, payload.adjustment_account_id, payload.liability_account_id, name)

    def _check_adjustment_account(self, cur, account_id: int, liability_account_id: int, loan_name: str) -> None:
        account = self._account(cur, account_id, loan_name)
        if not account["is_active"]:
            raise LedgerValidationError(f'Loan "{loan_name}": adjustment account "{account["name"]}" is inactive')
        if account["id"] == liability_account_id:
            raise LedgerValidationError(
                f'Loan "{loan_name}": adjustment account "{account["name"]}" can\'t be its own liability account'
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
                f'Loan "{payload.name}": liability account "{liability_name}" belongs to Loan "{other["name"]}" '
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


    # --- Loan reconciliations (#383) ---------------------------------------------------------

    def reconcile(self, loan_id: int, payload: LoanReconciliationCreate) -> LoanOut:
        """Record a Loan reconciliation (``record_reconciliation``) in its own transaction."""
        with self._transaction() as tx:
            tx.record_reconciliation(
                loan_id, reconciled_on=payload.reconciled_on, lender_balance=payload.lender_balance,
                adjustment_account_id=payload.adjustment_account_id,
            )
        return self.get(loan_id)

    def record_reconciliation(
        self, loan_id: int, *, reconciled_on: date, lender_balance: Decimal, adjustment_account_id: int | None = None,
    ) -> int:
        """Accept the lender's balance on ``reconciled_on`` as the truth; returns the reconciliation's id.

        The entry point for a reconciliation from any flow (the API, Renew's closing one, Pay
        out's closing one). Posts the Interest charges due up to the date (with one dated on it),
        then a Loan-owned ``reconciliation_adjustment`` entry for what is left of the difference,
        against ``adjustment_account_id`` (default: the Loan's interest expense account). From
        then on the account is frozen on and before the date; charges after it are recomputed
        from the reconciled balance. Must run inside a transaction (``on_connection``).
        """
        self._lock(loan_id)
        loan = self._charge_basis(loan_id)
        name = loan["name"]
        if reconciled_on <= loan["reconciled_on"]:
            raise LedgerValidationError(
                f'Loan "{name}" is already reconciled to {loan["reconciled_on"]}: '
                f"a new Loan reconciliation must be dated after it, not {reconciled_on}"
            )
        if reconciled_on > loan["end_date"]:
            raise LedgerValidationError(
                f'Loan "{name}" ends {loan["end_date"]}: it can\'t be reconciled to {reconciled_on}'
            )
        if reconciled_on > self._today():
            raise LedgerValidationError(f'Loan "{name}" can\'t be reconciled to {reconciled_on}, after today')
        account_id = adjustment_account_id or loan["interest_account_id"]
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                self._check_adjustment_account(cur, account_id, loan["liability_account_id"], name)
        self.recompute_charges(loan_id, after=reconciled_on, through=reconciled_on, charge_on_through=True)
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                adjustment = lender_balance - self._balance_owed(cur, loan["liability_account_id"], reconciled_on)
        entry_id = None
        if adjustment != 0:
            entry_id = self._ledger.create_loan_entry(JournalEntryWrite(
                entry_date=reconciled_on,
                summary=f"Loan reconciliation adjustment: {name}"[:200],
                lines=[
                    JournalLineIn(account_id=loan["liability_account_id"], amount=-adjustment),
                    JournalLineIn(account_id=account_id, amount=adjustment),
                ],
            ), loan_id=loan_id, kind="reconciliation_adjustment")
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    INSERT INTO loan_reconciliations (
                      loan_id, reconciled_on, lender_balance, adjustment_amount, adjustment_account_id,
                      adjustment_entry_id
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (
                        loan_id, reconciled_on, lender_balance, adjustment,
                        account_id if entry_id is not None else None, entry_id,
                    ),
                )
                reconciliation_id = cur.fetchone()["id"]
        # Charges already posted after the date were worked on the unreconciled balance.
        self.recompute_charges(loan_id, after=reconciled_on)
        return reconciliation_id

    def remove_reconciliation(self, loan_id: int, reconciliation_id: int) -> None:
        """Remove the Loan's latest reconciliation and its adjustment, unfreezing its period.

        Never the opening one, nor a paid-out Loan's closing one (#388). Charges after its date
        are recomputed without the adjustment; the charge dated on it stays, as an on-demand one
        would.
        """
        with self._transaction() as tx:
            tx._lock(loan_id)
            loan = tx._charge_basis(loan_id)
            with tx._connection_factory() as conn:
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute(
                        "SELECT id, reconciled_on, adjustment_entry_id FROM loan_reconciliations "
                        "WHERE loan_id = %s ORDER BY reconciled_on",
                        (loan_id,),
                    )
                    rows = cur.fetchall()
                    target = next((r for r in rows if r["id"] == reconciliation_id), None)
                    if target is None:
                        raise LedgerNotFoundError(
                            f'Loan "{loan["name"]}" has no Loan reconciliation {reconciliation_id}'
                        )
                    if target is rows[0]:
                        raise LedgerConflictError(
                            f'the opening Loan reconciliation of Loan "{loan["name"]}" can\'t be removed'
                        )
                    if target is rows[-1] and loan["end_date"] == target["reconciled_on"]:
                        cur.execute("SELECT name FROM loans WHERE predecessor_loan_id = %s", (loan_id,))
                        renewal = cur.fetchone()
                        if renewal is not None:
                            raise LedgerConflictError(
                                f'the closing Loan reconciliation of Loan "{loan["name"]}" on '
                                f'{target["reconciled_on"]} can\'t be removed: Loan "{renewal["name"]}" renewed it'
                            )

                    if loan["payout_date"] is not None and target["reconciled_on"] == loan["payout_date"]:
                        # Pay out has no undo yet: removing its closing reconciliation would leave a
                        # paid-out Loan unfrozen with its charges and penalty in place (#388).
                        raise LedgerConflictError(
                            f'Loan "{loan["name"]}" was paid out on {loan["payout_date"]}: its closing '
                            "Loan reconciliation can't be removed"
                        )
                    if target is not rows[-1]:
                        raise LedgerConflictError(
                            f'only the latest Loan reconciliation of Loan "{loan["name"]}" '
                            f"({rows[-1]['reconciled_on']}) can be removed, not the one on {target['reconciled_on']}"
                        )
                    cur.execute("DELETE FROM loan_reconciliations WHERE id = %s", (reconciliation_id,))
                    if target["adjustment_entry_id"] is not None:
                        cur.execute("DELETE FROM journal_entries WHERE id = %s", (target["adjustment_entry_id"],))
            tx.recompute_charges(loan_id, after=target["reconciled_on"])

    # --- Renew (#387) -------------------------------------------------------------------------

    def renew(self, loan_id: int, payload: LoanRenew) -> LoanOut:
        """Close a matured Loan at the lender's balance and open its Renewal; returns the Renewal.

        In one transaction under the maturing Loan's lock: record the closing Loan reconciliation
        dated its maturity date (``record_reconciliation``), then create the Renewal starting on
        that date (so it covers the days after it) at the lender's balance, filled in from the
        maturing Loan. ``reuse`` keeps the liability account; ``new`` creates one and moves the
        balance to it in a ``balance_transfer`` the Renewal owns, leaving the old account at zero.
        """
        with self._transaction() as tx:
            tx._lock(loan_id)
            old = tx._select(loan_id=loan_id)
            if not old:
                raise LedgerNotFoundError(f"loan {loan_id} not found")
            old = old[0]
            if old.payout_date is not None:
                raise LedgerConflictError(f'Loan "{old.name}" was paid out on {old.payout_date}: it can\'t be renewed')
            if old.renewal_loan_id is not None:
                raise LedgerConflictError(f'Loan "{old.name}" is already renewed by Loan "{old.renewal_loan_name}"')
            if old.maturity_date > self._today():
                raise LedgerValidationError(
                    f'Loan "{old.name}" matures on {old.maturity_date}: it can\'t be renewed before then'
                )
            tx.record_reconciliation(
                loan_id, reconciled_on=old.maturity_date, lender_balance=payload.lender_balance,
                adjustment_account_id=payload.adjustment_account_id,
            )
            lender_party_id = payload.lender_party_id or old.lender_party_id
            account = payload.account or ("reuse" if lender_party_id == old.lender_party_id else "new")
            liability_account_id = old.liability_account_id
            if account == "new":
                liability_account_id = tx._ledger.create_account(AccountCreate(
                    name=payload.new_account_name or old.renewal_defaults.new_account_name, type="liability",
                )).id
            frequency = payload.payment_frequency or old.payment_frequency
            second_day = payload.second_payment_day
            if second_day is None and frequency == "semi_monthly" == old.payment_frequency:
                second_day = old.second_payment_day
            try:
                renewal = LoanCreate(
                    name=payload.name or old.name,
                    lender_party_id=lender_party_id,
                    liability_account_id=liability_account_id,
                    interest_account_id=payload.interest_account_id or old.interest_account_id,
                    start_date=old.maturity_date,
                    maturity_date=payload.maturity_date,
                    amortization_months=payload.amortization_months or old.renewal_defaults.amortization_months,
                    compounding=payload.compounding or old.compounding,
                    odd_days_method=payload.odd_days_method or old.odd_days_method,
                    payment_frequency=frequency,
                    first_payment_date=payload.first_payment_date,
                    second_payment_day=second_day,
                    opening_balance=payload.lender_balance,
                    annual_rate=payload.annual_rate,
                    payment=payload.payment,
                    rate_change_policy=payload.rate_change_policy or old.rate_change_policy,
                    grace_days=payload.grace_days if payload.grace_days is not None else old.grace_days,
                )
            except ValidationError as exc:
                problems = "; ".join(error["msg"].removeprefix("Value error, ") for error in exc.errors())
                raise LedgerValidationError(f'Renewal of Loan "{old.name}": {problems}') from exc
            renewal_id = tx._insert_loan(
                renewal, predecessor_loan_id=loan_id,
                transfer_from=old.liability_account_id if account == "new" else None,
                inherited={
                    "lender_party_id": old.lender_party_id,
                    "liability_account_id": old.liability_account_id,
                    "interest_account_id": old.interest_account_id,
                },
            )
        return self.get(renewal_id)

    # --- Pay out (#388) -------------------------------------------------------------------------

    def payout(self, loan_id: int, payload: LoanPayoutIn) -> LoanOut:
        """End the Loan on ``payout_date``: charge interest to it, post the penalty, close to zero.

        In one transaction under the Loan's lock: the Interest charges due up to the payout date
        (with one dated on it), then the Loan-owned ``prepayment_penalty`` entry (Dr the penalty
        account, Cr the liability), then the Loan records its payout date and a closing Loan
        reconciliation to zero. If the account still owes (or is overpaid) after the penalty, the
        request must name ``adjustment_account_id``, else ``LoanPayoutBalanceError`` with the
        remaining balance and nothing is written: usually the payout payment isn't posted yet.
        """
        day = payload.payout_date
        with self._transaction() as tx:
            tx._lock(loan_id)
            loan = tx._charge_basis(loan_id)
            name = loan["name"]
            if loan["payout_date"] is not None:
                raise LedgerConflictError(f'Loan "{name}" was already paid out on {loan["payout_date"]}')
            with tx._connection_factory() as conn:
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute("SELECT name FROM loans WHERE predecessor_loan_id = %s", (loan_id,))
                    renewal = cur.fetchone()
            if renewal is not None:
                raise LedgerConflictError(
                    f'Loan "{name}" was renewed by Loan "{renewal["name"]}" at its maturity: it can\'t be paid out'
                )
            if day > loan["maturity_date"]:
                raise LedgerValidationError(
                    f'Loan "{name}" matures {loan["maturity_date"]}: it can\'t be paid out on {day}, after maturity'
                )
            if day > self._today():
                raise LedgerValidationError(f'Loan "{name}" can\'t be paid out on {day}, after today')
            if day <= loan["reconciled_on"]:
                raise LedgerValidationError(
                    f'Loan "{name}" is reconciled to {loan["reconciled_on"]}: it can only be paid out after then, '
                    f"not on {day}"
                )
            with tx._connection_factory() as conn:
                with conn.cursor(row_factory=dict_row) as cur:
                    if payload.penalty_account_id is not None:
                        tx._check_penalty_account(cur, payload.penalty_account_id, name)
                    if payload.adjustment_account_id is not None:
                        tx._check_adjustment_account(
                            cur, payload.adjustment_account_id, loan["liability_account_id"], name,
                        )
            tx.recompute_charges(loan_id, after=day, through=day, charge_on_through=True)
            if payload.penalty_amount is not None:
                tx._ledger.create_loan_entry(JournalEntryWrite(
                    entry_date=day,
                    summary=f"Prepayment penalty: {name}"[:200],
                    lines=[
                        JournalLineIn(account_id=payload.penalty_account_id, amount=payload.penalty_amount),
                        JournalLineIn(account_id=loan["liability_account_id"], amount=-payload.penalty_amount),
                    ],
                ), loan_id=loan_id, kind="prepayment_penalty")
            with tx._connection_factory() as conn:
                with conn.cursor(row_factory=dict_row) as cur:
                    remaining = tx._balance_owed(cur, loan["liability_account_id"], day)
                    if remaining != 0 and payload.adjustment_account_id is None:
                        raise LoanPayoutBalanceError(
                            f'Loan "{name}": liability account "{loan["liability_account_name"]}" still owes '
                            f"{remaining} at {day} after the Interest charges and penalty; post the payout "
                            "payment first, or name an account to absorb it",
                            remaining_balance=remaining,
                        )
                    # The Loan now ends on the payout date: lines after it are no longer the Loan's.
                    cur.execute("UPDATE loans SET payout_date = %s WHERE id = %s", (day, loan_id))
            tx.record_reconciliation(
                loan_id, reconciled_on=day, lender_balance=Decimal("0"),
                adjustment_account_id=payload.adjustment_account_id,
            )
        return self.get(loan_id)

    def _check_penalty_account(self, cur, account_id: int, loan_name: str) -> None:
        account = self._account(cur, account_id, loan_name)
        if account["type"] != "expense":
            raise LedgerValidationError(
                f'Loan "{loan_name}": penalty account "{account["name"]}" is a {account["type"]} account, '
                "not an expense account"
            )
        if not account["is_active"]:
            raise LedgerValidationError(f'Loan "{loan_name}": penalty account "{account["name"]}" is inactive')

    # --- Interest charges (#381) ---------------------------------------------------------------

    def after_journal_write(self, touched: Iterable[tuple[int, date]]) -> None:
        """The posting hook: a journal write touched these (account, date) lines; Loans catch up.

        Runs in the journal write's transaction (bind with ``on_connection``) and as its Actor;
        it needs no Loan Permission. For each Loan whose account has a touched line from its
        start date to its end, in ascending id order under its advisory lock: refuse a line on or
        before the latest Loan reconciliation (the opening one freezes the start date, which is
        otherwise outside the Loan), then recompute charges after the earliest touched date, up
        to the later of the previous charge horizon and the latest touched date.
        """
        by_account: dict[int, list[date]] = {}
        for account_id, day in touched:
            by_account.setdefault(account_id, []).append(day)
        if not by_account:
            return
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT id, liability_account_id, start_date, COALESCE(payout_date, maturity_date) AS end_date
                    FROM loans WHERE liability_account_id = ANY(%s) ORDER BY id
                    """,
                    (list(by_account),),
                )
                loans = cur.fetchall()
        for loan in loans:
            days = [d for d in by_account[loan["liability_account_id"]] if loan["start_date"] <= d <= loan["end_date"]]
            if not days:
                continue
            self._lock(loan["id"])
            self.refuse_frozen(loan["id"], min(days))
            self.recompute_charges(loan["id"], after=min(days), through=max(days))

    def post_interest_to(self, loan_id: int, as_of: date) -> LoanOut:
        """Post every Interest charge due up to ``as_of``, including a partial one dated ``as_of`` (#382).

        The on-demand catch-up (month-end, year-end). ``as_of`` must be after the latest Loan
        reconciliation, not after today and not after the Loan's end. Charges already posted
        after ``as_of`` are recomputed so the next one covers only the days after it.
        """
        with self._transaction() as tx:
            tx._lock(loan_id)
            loan = tx._charge_basis(loan_id)
            if as_of > self._today():
                raise LedgerValidationError(
                    f'Interest on Loan "{loan["name"]}" can\'t be posted to {as_of}: that is after today'
                )
            if as_of > loan["end_date"]:
                raise LedgerValidationError(
                    f'Interest on Loan "{loan["name"]}" can\'t be posted to {as_of}: it ends on {loan["end_date"]}'
                )
            tx.refuse_frozen(loan_id, as_of)
            tx.recompute_charges(loan_id, after=as_of, through=as_of, charge_on_through=True)
        return self.get(loan_id)

    def refuse_frozen(self, loan_id: int, day: date) -> None:
        """Refuse a change dated ``day`` if it is on or before the Loan's latest reconciliation."""
        loan = self._charge_basis(loan_id)
        if day <= loan["reconciled_on"]:
            raise LedgerValidationError(
                f'Loan "{loan["name"]}" is reconciled to {loan["reconciled_on"]}: nothing on its account '
                f'"{loan["liability_account_name"]}" dated {day} (on or before then) can change'
            )

    def recompute_charges(
        self, loan_id: int, *, after: date, through: date | None = None, charge_on_through: bool = False,
    ) -> None:
        """Replace the Loan's Interest charges dated after ``after`` with the ones now due.

        The entry point for anything that changes what charges are computed from (#381 hook,
        #382 changes and terms, #383 on-demand, #384 reconciliations, #385 payout). Charges are
        posted up to the later of the previous charge horizon (the latest charge before this
        call) and ``through``, but never after today or the Loan's end. Off-schedule charges
        that were deleted (on-demand ones) are posted again on their dates; ``charge_on_through``
        adds one on ``through`` itself. The caller checks the freeze (``refuse_frozen``) first;
        this takes the Loan's lock and must run inside a transaction (``on_connection``).
        """
        self._lock(loan_id)
        loan = self._charge_basis(loan_id)
        if after < loan["reconciled_on"]:
            raise LedgerValidationError(
                f'Loan "{loan["name"]}" is reconciled to {loan["reconciled_on"]}: its Interest charges '
                f"from {after} can't be recomputed"
            )
        terms = _calc_terms(loan)
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT entry_date FROM journal_entries
                    WHERE loan_id = %s AND loan_entry_kind = 'interest_charge' AND entry_date > %s
                    """,
                    (loan_id, after),
                )
                deleted = [r["entry_date"] for r in cur.fetchall()]
                cur.execute(
                    """
                    DELETE FROM journal_entries
                    WHERE loan_id = %s AND loan_entry_kind = 'interest_charge' AND entry_date > %s
                    """,
                    (loan_id, after),
                )
                cur.execute(
                    """
                    SELECT MAX(entry_date) AS last FROM journal_entries
                    WHERE loan_id = %s AND loan_entry_kind = 'interest_charge'
                    """,
                    (loan_id,),
                )
                last_charge = cur.fetchone()["last"]
                since = max(d for d in (loan["start_date"], loan["reconciled_on"], last_charge) if d is not None)
                horizon = max([since, *deleted, *([through] if through else [])])
                until = min(horizon, self._today(), loan["end_date"])
                if until <= since:
                    return
                balance = self._balance_owed(cur, loan["liability_account_id"], since)
                cur.execute(
                    """
                    SELECT je.entry_date, -SUM(jl.amount) AS owed
                    FROM journal_lines jl JOIN journal_entries je ON je.id = jl.entry_id
                    WHERE jl.account_id = %s AND je.entry_date > %s AND je.entry_date <= %s
                    GROUP BY je.entry_date ORDER BY je.entry_date
                    """,
                    (loan["liability_account_id"], since, until),
                )
                activity = [(r["entry_date"], Decimal(r["owed"])) for r in cur.fetchall()]
                cur.execute(
                    """
                    SELECT effective_date, annual_rate FROM loan_changes
                    WHERE loan_id = %s AND annual_rate IS NOT NULL ORDER BY effective_date
                    """,
                    (loan_id,),
                )
                rates = [(r["effective_date"], Decimal(r["annual_rate"])) for r in cur.fetchall()]
        extra = [d for d in deleted if d not in set(charge_dates(terms, after=since, until=until))]
        if charge_on_through and through is not None:
            extra.append(through)
        for charge in interest_charges(
            terms, since=since, balance=balance, until=until, rates=rates, activity=activity, extra_dates=extra,
        ):
            self._ledger.create_loan_entry(JournalEntryWrite(
                entry_date=charge.date,
                summary=f"Interest charge: {loan['name']}"[:200],
                lines=[
                    JournalLineIn(account_id=loan["interest_account_id"], amount=charge.amount),
                    JournalLineIn(account_id=loan["liability_account_id"], amount=-charge.amount),
                ],
            ), loan_id=loan_id, kind="interest_charge")

    def _lock(self, loan_id: int) -> None:
        with self._connection_factory() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOAN_LOCK_BASE + loan_id,))

    def _charge_basis(self, loan_id: int) -> dict:
        """The Loan's terms, accounts, range end and latest reconciliation date."""
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT l.*, COALESCE(l.payout_date, l.maturity_date) AS end_date,
                           a.name AS liability_account_name,
                           (SELECT MAX(r.reconciled_on) FROM loan_reconciliations r WHERE r.loan_id = l.id)
                             AS reconciled_on
                    FROM loans l JOIN accounts a ON a.id = l.liability_account_id
                    WHERE l.id = %s
                    """,
                    (loan_id,),
                )
                loan = cur.fetchone()
        if loan is None:
            raise LedgerNotFoundError(f"loan {loan_id} not found")
        if loan["reconciled_on"] is None:
            loan["reconciled_on"] = loan["start_date"]
        return loan


    # --- rate and payment changes, term corrections (#385) -----------------------------------

    def add_change(self, loan_id: int, payload: LoanChangeCreate) -> LoanOut:
        """Record a rate change, payment change or both, and recompute the charges it affects.

        A rate without a payment follows the Loan's policy: ``held`` stores no payment (the one in
        effect carries on), ``recalculated`` stores the payment that repays what is owed going into
        the effective date over the amortization left then (owed per the account up to today,
        projected beyond). Refused on or before the latest Loan reconciliation or after the end.
        """
        with self._transaction() as tx:
            tx._add_change(loan_id, payload)
        return self.get(loan_id)

    def delete_change(self, loan_id: int, change_id: int) -> None:
        """Delete a change dated after the latest Loan reconciliation, and recompute the charges it affected."""
        with self._transaction() as tx:
            tx._delete_change(loan_id, change_id)

    def patch(self, loan_id: int, payload: LoanPatch) -> LoanOut:
        """Correct a Loan's terms; Interest charges are recomputed from the earliest date they affect.

        Refused when that date is on or before the latest Loan reconciliation. Terms that don't
        change Interest charges (name, lender, grace days, policy, amortization, the opening
        payment, ...) are always correctable; a changed policy only affects changes added later.
        """
        with self._transaction() as tx:
            tx._patch(loan_id, payload)
        return self.get(loan_id)

    def _add_change(self, loan_id: int, payload: LoanChangeCreate) -> None:
        self._lock(loan_id)
        loan = self._charge_basis(loan_id)
        effective = payload.effective_date
        self._refuse_frozen_term(loan, effective, f"a change dated {effective}")
        if effective > loan["end_date"]:
            raise LedgerValidationError(
                f'Loan "{loan["name"]}" ends on {loan["end_date"]}: a change dated {effective} is after it'
            )
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    "SELECT 1 FROM loan_changes WHERE loan_id = %s AND effective_date = %s", (loan_id, effective),
                )
                if cur.fetchone() is not None:
                    raise LedgerConflictError(
                        f'Loan "{loan["name"]}" already has a change dated {effective}; delete it first'
                    )
                payment = payload.payment
                if payment is None and loan["rate_change_policy"] == "recalculated":
                    payment = self._recalculated_payment(cur, loan, payload)
                cur.execute(
                    "INSERT INTO loan_changes (loan_id, effective_date, annual_rate, payment) VALUES (%s, %s, %s, %s)",
                    (loan_id, effective, payload.annual_rate, payment),
                )
        if payload.annual_rate is not None:
            self.recompute_charges(loan_id, after=effective)

    def _recalculated_payment(self, cur, loan: dict, payload: LoanChangeCreate) -> Decimal | None:
        """The payment ``recalculated`` derives for a rate change, from the books as they stand today."""
        basis = max(min(payload.effective_date - timedelta(days=1), self._today()), loan["start_date"])
        cur.execute(
            "SELECT effective_date, annual_rate, payment FROM loan_changes WHERE loan_id = %s ORDER BY effective_date",
            (loan["id"],),
        )
        stored = [LoanChange(r["effective_date"], r["annual_rate"], r["payment"]) for r in cur.fetchall()]
        in_effect = [c for c in stored if c.effective_date <= basis]
        projection = project_schedule(
            _calc_terms(loan),
            from_date=basis,
            balance=self._balance_owed(cur, loan["liability_account_id"], basis),
            annual_rate=next(c.annual_rate for c in reversed(in_effect) if c.annual_rate is not None),
            payment=next(c.payment for c in reversed(in_effect) if c.payment is not None),
            changes=[*stored, LoanChange(payload.effective_date, payload.annual_rate)],
            policy="recalculated",
        )
        return next(c.payment for c in projection.changes if c.effective_date == payload.effective_date)

    def _delete_change(self, loan_id: int, change_id: int) -> None:
        self._lock(loan_id)
        loan = self._charge_basis(loan_id)
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    "SELECT effective_date, annual_rate FROM loan_changes WHERE id = %s AND loan_id = %s",
                    (change_id, loan_id),
                )
                change = cur.fetchone()
                if change is None:
                    raise LedgerNotFoundError(f'Loan "{loan["name"]}" has no change {change_id}')
                effective = change["effective_date"]
                self._refuse_frozen_term(loan, effective, f"its change dated {effective}")
                cur.execute("DELETE FROM loan_changes WHERE id = %s", (change_id,))
        if change["annual_rate"] is not None:
            self.recompute_charges(loan_id, after=effective)

    def _patch(self, loan_id: int, payload: LoanPatch) -> None:
        self._lock(loan_id)
        current = self.get(loan_id)
        fields = payload.model_dump(exclude_unset=True)
        opening_change = current.changes[0]
        merged = self._merged_terms(current, fields)
        old_terms, new_terms = current.calc_terms(), merged.calc_terms()
        loan = self._charge_basis(loan_id)

        if current.renewal_loan_id is not None and merged.maturity_date != current.maturity_date:
            raise LedgerConflictError(
                f'Loan "{current.name}" was renewed by Loan "{current.renewal_loan_name}" at its maturity: '
                "its maturity date can't change"
            )

        affected: list[date] = []
        latest = max(old_terms.maturity_date, new_terms.maturity_date)
        old_dates = set(charge_dates(old_terms, after=current.start_date, until=latest))
        new_dates = set(charge_dates(new_terms, after=current.start_date, until=latest))
        if old_dates != new_dates:
            affected.append(min(old_dates ^ new_dates))
        if (
            merged.compounding != current.compounding
            or merged.odd_days_method != current.odd_days_method
            or merged.annual_rate != opening_change.annual_rate
        ):
            affected.append(current.start_date + timedelta(days=1))
        if merged.maturity_date != current.maturity_date:
            affected.append(min(merged.maturity_date, current.maturity_date) + timedelta(days=1))
        if merged.interest_account_id != current.interest_account_id:
            affected.append(loan["reconciled_on"] + timedelta(days=1))
        earliest = min(affected) if affected else None
        if earliest is not None:
            self._refuse_frozen_term(loan, earliest, f"the corrected terms change Interest charges from {earliest}")

        loan_columns = {k: v for k, v in fields.items() if k not in ("annual_rate", "payment")}
        if merged.interest_adjustment_date != current.interest_adjustment_date:
            # Worked out from the mode and the first payment date, never set directly.
            loan_columns["interest_adjustment_date"] = merged.interest_adjustment_date
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                # Only a lender or interest account that actually changes is checked; the
                # others keep their association even if since deactivated.
                existing = {
                    "lender_party_id": current.lender_party_id,
                    "liability_account_id": current.liability_account_id,
                    "interest_account_id": current.interest_account_id,
                }
                if any(getattr(merged, field) != existing[field] for field in existing):
                    self._check_parties_and_accounts(cur, merged, existing=existing)
                if loan_columns:
                    assignments = ", ".join(f"{column} = %({column})s" for column in loan_columns)
                    try:
                        cur.execute(f"UPDATE loans SET {assignments} WHERE id = %(id)s", {**loan_columns, "id": loan_id})
                    except errors.ExclusionViolation as exc:
                        raise LedgerConflictError(
                            f'Loan "{current.name}": liability account "{current.liability_account_name}" belongs '
                            f"to another Loan after {current.maturity_date}, so its maturity can't move to "
                            f"{merged.maturity_date}"
                        ) from exc
                    except errors.CheckViolation as exc:
                        raise LedgerValidationError(
                            f'Loan "{current.name}": the corrected terms are inconsistent ({exc.diag.constraint_name})'
                        ) from exc
                if {"annual_rate", "payment"} & fields.keys():
                    cur.execute(
                        "UPDATE loan_changes SET annual_rate = %s, payment = %s WHERE id = %s",
                        (merged.annual_rate, merged.payment, opening_change.id),
                    )
        if earliest is not None:
            self.recompute_charges(loan_id, after=earliest - timedelta(days=1))

    @staticmethod
    def _merged_terms(current: LoanOut, fields: dict) -> LoanCreate:
        """The Loan's terms with ``fields`` applied, validated as a whole as on create."""
        opening_change = current.changes[0]
        values = {
            name: getattr(current, name)
            for name in LoanCreate.model_fields
            if name not in ("opening_balance", "annual_rate", "payment", "adjustment_account_id")
        }
        values.update(
            opening_balance=current.reconciliations[0].lender_balance,
            annual_rate=opening_change.annual_rate,
            payment=opening_change.payment,
        )
        values.update(fields)
        try:
            return LoanCreate.model_validate(values)
        except ValidationError as exc:
            problems = "; ".join(str(error["msg"]).removeprefix("Value error, ") for error in exc.errors())
            raise LedgerValidationError(f'Loan "{current.name}": {problems}') from exc

    @staticmethod
    def _refuse_frozen_term(loan: dict, day: date, what: str) -> None:
        if day <= loan["reconciled_on"]:
            raise LedgerValidationError(
                f'Loan "{loan["name"]}" is reconciled to {loan["reconciled_on"]}: nothing dated on or before '
                f"then can change ({what})"
            )


def _calc_terms(loan: dict) -> LoanTerms:
    return LoanTerms(**{name: loan[name] for name in LoanTerms.__dataclass_fields__})



def _projection_of(terms: LoanTermsIn) -> tuple[Decimal, Decimal, Projection]:
    """The standard payment, the payment used, and the projected schedule from the start date."""
    standard = standard_payment(
        terms.opening_balance, terms.annual_rate, terms.compounding, terms.payment_frequency,
        terms.amortization_months,
    )
    payment = terms.payment if terms.payment is not None else standard
    projection = project_schedule(
        terms.calc_terms(), from_date=terms.start_date, balance=terms.opening_balance,
        annual_rate=terms.annual_rate, payment=payment,
    )
    return standard, payment, projection


def _balance_after_first_payment(projection: Projection) -> Decimal | None:
    return next((row.balance for row in projection.rows if row.kind == "payment"), None)


def _first_payment_check(terms: LoanPreviewIn, ours: Decimal | None, lenders: Decimal) -> FirstPaymentCheckOut | None:
    if ours is None:
        return None
    suggestions: list[FirstPaymentSuggestionOut] = []
    if ours != lenders:
        other = "compound" if terms.odd_days_method == "simple" else "simple"
        for shift in (-1, 0, 1):
            for method in (terms.odd_days_method, other):
                if shift == 0 and method == terms.odd_days_method:
                    continue
                start = terms.start_date + timedelta(days=shift)
                try:
                    candidate = LoanTermsIn.model_validate({
                        **terms.model_dump(exclude={"first_payment_balance"}),
                        "start_date": start, "odd_days_method": method,
                    })
                except ValidationError:
                    continue  # e.g. the first payment would no longer come after the start
                balance = _balance_after_first_payment(_projection_of(candidate)[2])
                if balance == lenders:
                    suggestions.append(FirstPaymentSuggestionOut(
                        start_date=start, odd_days_method=method, calculated_balance=balance,
                    ))
    return FirstPaymentCheckOut(
        first_payment_date=terms.first_payment_date, lender_balance=lenders, calculated_balance=ours,
        difference=ours - lenders, matches=ours == lenders, suggestions=suggestions,
    )
