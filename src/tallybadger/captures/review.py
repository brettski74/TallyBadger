"""Capture review rules (#365): what in a Capture is doubtful enough to hold it for a person.

``assess`` is pure over the database as it stands now, so the same call recomputes the reasons
when a reviewer edits a pending Capture (#366). Every applicable reason is returned, not just
the first. ``post_failed`` is not assessed here: it is recorded when posting itself fails.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Protocol

from psycopg.rows import dict_row

from tallybadger.captures.models import DuplicateMatch, ReviewReason
from tallybadger.ledger.service import LedgerValidationError

DUPLICATE_WINDOW = timedelta(days=14)
# What posting a Bill creates: a one-off accrual plan and its attached document.
REQUIRED_PERMISSIONS = ("accrual-plans:create", "attachments:create")


class CaptureFields(Protocol):
    """The entered details the rules read; ``CaptureDetails`` and ``CaptureOut`` both fit."""

    party_id: int | None
    party_name: str | None
    expense_account_id: int
    amount: Decimal
    bill_date: date
    payment_kind: str
    cash_account_id: int | None


@dataclass(frozen=True)
class Assessment:
    reasons: list[ReviewReason] = field(default_factory=list)
    known_party_id: int | None = None
    """The party id if that party exists; a Capture can't reference a party that doesn't."""
    known_cash_account_id: int | None = None
    """The cash account id if that account exists."""


class CaptureReviewRules:
    def __init__(self, connection_factory: Callable[[], AbstractContextManager]) -> None:
        self._connection_factory = connection_factory

    def assess(
        self, capture: CaptureFields, role_permissions: frozenset[str], *,
        subject: str = "the API key's User's Role",
    ) -> Assessment:
        """The reasons ``capture`` needs review, given ``role_permissions``, which belong to ``subject``.

        Raises ``LedgerValidationError`` when the expense account doesn't exist: the Capture
        can't be stored without it.
        """
        reasons: list[ReviewReason] = []
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                party = self._party_reasons(cur, capture, reasons)
                self._expense_account_reasons(cur, capture, reasons)
                cash_id = self._cash_account_reasons(cur, capture, reasons)
        if party is not None:
            reasons.extend(self._duplicate_reasons(party["id"], capture))
        missing = [p for p in REQUIRED_PERMISSIONS if p not in role_permissions]
        if missing:
            reasons.append(ReviewReason(
                code="not_permitted",
                message=f"{subject} lacks {', '.join(missing)}, needed to post a Bill",
            ))
        return Assessment(
            reasons=reasons,
            known_party_id=party["id"] if party else None,
            known_cash_account_id=cash_id,
        )

    def possible_duplicates(self, party_id: int, amount: Decimal, bill_date: date) -> list[DuplicateMatch]:
        """Journal entries for ``party_id`` with a line of the same absolute ``amount``, or whose open
        payable obligation has that amount, dated within 14 days either side of ``bill_date``."""
        low, high = bill_date - DUPLICATE_WINDOW, bill_date + DUPLICATE_WINDOW
        matches: dict[int, DuplicateMatch] = {}
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT DISTINCT e.id, e.entry_date, e.summary
                    FROM journal_entries e JOIN journal_lines l ON l.entry_id = e.id
                    WHERE l.party_id = %s AND ABS(l.amount) = %s AND e.entry_date BETWEEN %s AND %s
                    """,
                    (party_id, amount, low, high),
                )
                for row in cur.fetchall():
                    matches[row["id"]] = DuplicateMatch(
                        journal_entry_id=row["id"], entry_date=row["entry_date"],
                        amount=amount, summary=row["summary"],
                    )
                cur.execute(
                    """
                    SELECT o.id AS obligation_id, e.id, e.entry_date, e.summary
                    FROM accrual_obligations o JOIN journal_entries e ON e.id = o.source_entry_id
                    WHERE o.party_id = %s AND o.obligation_type = 'payable'
                      AND o.status IN ('open', 'partially_settled') AND o.original_amount = %s
                      AND e.entry_date BETWEEN %s AND %s
                    ORDER BY o.id
                    """,
                    (party_id, amount, low, high),
                )
                for row in cur.fetchall():
                    known = matches.get(row["id"])
                    if known is not None:
                        known.obligation_id = known.obligation_id or row["obligation_id"]
                        continue
                    matches[row["id"]] = DuplicateMatch(
                        journal_entry_id=row["id"], obligation_id=row["obligation_id"],
                        entry_date=row["entry_date"], amount=amount, summary=row["summary"],
                    )
        return sorted(matches.values(), key=lambda m: (m.entry_date, m.journal_entry_id))

    def _duplicate_reasons(self, party_id: int, capture: CaptureFields) -> list[ReviewReason]:
        matches = self.possible_duplicates(party_id, capture.amount, capture.bill_date)
        if not matches:
            return []
        ids = ", ".join(str(m.journal_entry_id) for m in matches)
        return [ReviewReason(
            code="possible_duplicate",
            message=(
                f"{len(matches)} existing journal entr{'y' if len(matches) == 1 else 'ies'} "
                f"(id {ids}) for this party have amount {capture.amount} within 14 days of "
                f"{capture.bill_date}"
            ),
            matches=matches,
        )]

    @staticmethod
    def _party_reasons(cur, capture: CaptureFields, reasons: list[ReviewReason]) -> dict | None:
        party = None
        if capture.party_id is not None:
            cur.execute("SELECT id, name, is_active FROM parties WHERE id = %s", (capture.party_id,))
            party = cur.fetchone()
        if party is None:
            if capture.party_id is not None:
                what = f"party {capture.party_id} does not exist"
            else:
                what = f'party "{capture.party_name or "(none)"}" is not an existing party'
            reasons.append(ReviewReason(code="unknown_party", message=what))
        elif not party["is_active"]:
            reasons.append(ReviewReason(
                code="inactive_party",
                message=f'party "{party["name"]}" (id={party["id"]}) is inactive',
            ))
        return party

    @staticmethod
    def _expense_account_reasons(cur, capture: CaptureFields, reasons: list[ReviewReason]) -> None:
        cur.execute(
            "SELECT name, is_active FROM accounts WHERE id = %s", (capture.expense_account_id,),
        )
        row = cur.fetchone()
        if row is None:
            raise LedgerValidationError(f"expense account {capture.expense_account_id} not found")
        if not row["is_active"]:
            reasons.append(ReviewReason(
                code="inactive_account",
                message=f'expense account "{row["name"]}" (id={capture.expense_account_id}) is inactive',
            ))

    @staticmethod
    def _cash_account_reasons(cur, capture: CaptureFields, reasons: list[ReviewReason]) -> int | None:
        """The cash account's id if it exists (for storage); adds the reasons it can't be paid from."""
        known: int | None = None
        row = None
        if capture.cash_account_id is not None:
            cur.execute(
                "SELECT id, name, type, is_active FROM accounts WHERE id = %s",
                (capture.cash_account_id,),
            )
            row = cur.fetchone()
            known = row["id"] if row else None
        if capture.payment_kind != "cash":
            return known
        if capture.cash_account_id is None:
            message = "cash account is required for payment kind cash"
        elif row is None:
            message = f"cash account {capture.cash_account_id} does not exist"
        elif row["type"] != "asset":
            message = f'cash account "{row["name"]}" (id={row["id"]}) is type {row["type"]}, not a cash account'
        elif not row["is_active"]:
            reasons.append(ReviewReason(
                code="inactive_account",
                message=f'cash account "{row["name"]}" (id={row["id"]}) is inactive',
            ))
            return known
        else:
            return known
        reasons.append(ReviewReason(code="invalid_cash_account", message=message))
        return known
