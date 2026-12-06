"""Loan warnings (#386): pure functions, no database.

Warnings are worked out live from a Loan's terms, its changes, the payments on its account and
its projected Amortization schedule; they are never stored, so a late payment's warning clears
itself once the payment is posted. Only their acknowledgements are stored, by key
(``<kind>:<ISO date>``). Warnings never block posting.

A payment matches a scheduled payment date when it is within the grace period either side of
it; a matched payment below the Interest charged for its period warns that the balance grew,
as does a projected one below its period's interest. Each scheduled date takes at most one payment: the nearest in date (then the nearest in
amount to the payment expected). A separate interest adjustment date takes a payment near it
too, with no amount expected. Every other payment is a prepayment.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal, Protocol, get_args

from tallybadger.loans.calc import LoanChange, LoanTerms, scheduled_payment_dates

WarningKind = Literal[
    "missed_payment", "short_payment", "prepayment", "payment_below_interest", "matured_with_balance",
]
WARNING_KINDS: tuple[str, ...] = get_args(WarningKind)
INFORMATION_KINDS = frozenset({"prepayment"})
"""Shown as information rather than as a problem; they still count until acknowledged."""


@dataclass(frozen=True)
class LoanWarning:
    kind: WarningKind
    date: date
    """The date it concerns: the scheduled date, the payment's date, the change's date or maturity."""
    message: str

    @property
    def key(self) -> str:
        return warning_key(self.kind, self.date)

    @property
    def information(self) -> bool:
        return self.kind in INFORMATION_KINDS


def warning_key(kind: str, on: date) -> str:
    return f"{kind}:{on.isoformat()}"


def parse_warning_key(key: str) -> tuple[str, date]:
    """``(kind, date)`` from a key; ``ValueError`` names what is wrong."""
    kind, sep, day = key.partition(":")
    if not sep or kind not in WARNING_KINDS:
        raise ValueError(f"warning key {key!r} must be <kind>:<YYYY-MM-DD> with kind one of {', '.join(WARNING_KINDS)}")
    try:
        return kind, date.fromisoformat(day)
    except ValueError:
        raise ValueError(f"warning key {key!r} has no valid ISO date after the kind") from None


class ProjectedRow(Protocol):
    date: date
    kind: str
    payment: Decimal
    interest: Decimal


def expected_payment(changes: Sequence[LoanChange], on: date) -> Decimal | None:
    """The payment in effect on ``on``: the latest change with a payment effective on or before it."""
    found = None
    for change in sorted(changes, key=lambda c: c.effective_date):
        if change.effective_date > on:
            break
        if change.payment is not None:
            found = Decimal(change.payment)
    return found


def loan_warnings(
    terms: LoanTerms,
    *,
    today: date,
    grace_days: int,
    changes: Sequence[LoanChange],
    payments: Iterable[tuple[date, Decimal]],
    charges: Iterable[tuple[date, Decimal]] = (),
    projected: Sequence[ProjectedRow] = (),
    balance_at_maturity: Decimal = Decimal("0"),
    payout_date: date | None = None,
    renewed: bool = False,
) -> list[LoanWarning]:
    """The Loan's live warnings on ``today``, by date then kind.

    ``payments`` are the amounts paid on the Loan's account after its start date up to today,
    ``charges`` its posted Interest charges, ``projected`` the Amortization schedule from today
    (empty once the Loan has ended), and ``balance_at_maturity`` what is owed at maturity once
    it has passed.
    """
    end = payout_date or terms.maturity_date
    grace = timedelta(days=grace_days)
    pending = sorted(
        ((d, Decimal(a)) for d, a in payments if terms.start_date < d <= end),
        key=lambda p: p[0],
    )
    found: list[LoanWarning] = []

    def take(target: date, expected: Decimal | None) -> tuple[date, Decimal] | None:
        near = [p for p in pending if abs(p[0] - target) <= grace]
        if not near:
            return None
        best = min(near, key=lambda p: (abs(p[0] - target), abs(p[1] - expected) if expected else 0))
        pending.remove(best)
        return best

    iad = terms.interest_adjustment_date
    separate_iad = iad is not None and terms.interest_adjustment_mode == "separate" and terms.start_date < iad <= end
    if separate_iad:
        take(iad, None)

    charged = [(d, Decimal(a)) for d, a in charges]
    # A period's interest is what was charged after the previous scheduled date (or after the
    # separately paid interest adjustment) up to its own.
    period_start = iad if separate_iad else terms.start_date
    for due in scheduled_payment_dates(terms, after=terms.start_date, until=min(end, today + grace)):
        since, period_start = period_start, due
        expected = expected_payment(changes, due)
        if expected is None:
            continue
        match = take(due, expected)
        if match is None:
            if today > due + grace:
                found.append(LoanWarning(
                    "missed_payment", due,
                    f"No payment within {grace_days} days of the payment of {expected} scheduled for {due}",
                ))
            continue
        paid_on, amount = match
        interest = sum((a for d, a in charged if since < d <= due), Decimal("0"))
        if amount < interest:
            found.append(LoanWarning(
                "payment_below_interest", due,
                f"The payment of {amount} on {paid_on} doesn't cover the {interest} of interest charged for "
                f"the period to {due}: the balance owed grew",
            ))
        if amount < expected:
            found.append(LoanWarning(
                "short_payment", due,
                f"The payment of {amount} on {paid_on} is {expected - amount} short of the {expected} "
                f"scheduled for {due}",
            ))
        elif amount > expected:
            found.append(LoanWarning(
                "prepayment", paid_on,
                f"The payment of {amount} on {paid_on} is {amount - expected} more than the {expected} "
                f"scheduled for {due}",
            ))

    for paid_on, amount in pending:
        found.append(LoanWarning(
            "prepayment", paid_on,
            f"The payment of {amount} on {paid_on} has no scheduled payment within {grace_days} days",
        ))

    found.extend(_payments_below_interest(projected, changes))

    if today > terms.maturity_date and payout_date is None and not renewed and balance_at_maturity > 0:
        found.append(LoanWarning(
            "matured_with_balance", terms.maturity_date,
            f"Matured on {terms.maturity_date} with {balance_at_maturity} still owed, and has no Renewal or payout",
        ))

    # Two payments of one kind on one date share a key: keep the first.
    unique: dict[str, LoanWarning] = {}
    for warning in sorted(found, key=lambda w: (w.date, WARNING_KINDS.index(w.kind))):
        unique.setdefault(warning.key, warning)
    return list(unique.values())


def _payments_below_interest(
    projected: Sequence[ProjectedRow], changes: Sequence[LoanChange],
) -> list[LoanWarning]:
    """One warning per run of terms (dated by the change that started it) whose payment doesn't cover a period's interest."""
    starts = sorted(c.effective_date for c in changes)
    flagged: dict[date, LoanWarning] = {}
    for row in projected:
        if row.kind != "payment" or row.payment >= row.interest:
            continue
        regime = max((d for d in starts if d <= row.date), default=row.date)
        flagged.setdefault(regime, LoanWarning(
            "payment_below_interest", regime,
            f"The payment of {row.payment} due {row.date} doesn't cover that period's interest of "
            f"{row.interest}: the balance owed grows",
        ))
    return list(flagged.values())
