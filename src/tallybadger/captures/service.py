"""Capture storage and posting (#364).

An upload is stored as a Capture first (ADR-0006), then posted as a Bill through the same
domain operation the desktop scan-a-bill flow uses, supplied with the phone's PDF instead of
a scan. The ``LedgerService`` handed in already acts as the request's Actor, so the Bill and
the Capture are attributed to the API key's User and key name.

Capture review rules (#365) are not here yet: a Capture that cannot be posted cleanly is
rejected with a validation error and stores nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from uuid import UUID

from psycopg import errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from tallybadger.audit import Actor, audit_columns_sql
from tallybadger.captures.models import CaptureDetails, CaptureOut, CaptureStatusOut
from tallybadger.ledger.models import AccrualPlanScanCreate, SettlementAllocationIn, SettlementWrite
from tallybadger.ledger.service import (
    LedgerConflictError,
    LedgerError,
    LedgerService,
    LedgerValidationError,
)

PDF_MIME = "application/pdf"

_COLUMNS = f"""
    id, client_id, status, review_reasons, party_id, party_name, expense_account_id, amount,
    bill_date, due_date, summary, external_reference, payment_kind, cash_account_id,
    captured_at, mime_type, page_count, (document IS NOT NULL) AS has_document,
    accrual_plan_id, journal_entry_id, settlement_entry_id, merged_entry_id,
    uploaded_by, uploaded_via, discard_reason, {audit_columns_sql()}
"""


class CaptureOwnedByAnotherUserError(LedgerConflictError):
    """The ``client_id`` was uploaded with another User's key."""


class CaptureService:
    def __init__(
        self,
        ledger: LedgerService,
        connection_factory: Callable[[], AbstractContextManager],
    ) -> None:
        self._ledger = ledger
        self._connection_factory = connection_factory

    def upload(
        self, details: CaptureDetails, document: bytes, uploader: Actor,
    ) -> tuple[CaptureOut, bool]:
        """Store and post a Capture; returns it and whether this call created it."""
        existing = self._get_by_client_id(details.client_id)
        if existing is not None:
            return self._for_uploader(existing, details.client_id, uploader), False

        self._validate(details)
        try:
            capture_id = self._insert(details, document, uploader)
        except errors.UniqueViolation:
            # A concurrent retry of the same upload won the insert.
            existing = self._get_by_client_id(details.client_id)
            assert existing is not None
            return self._for_uploader(existing, details.client_id, uploader), False

        try:
            bill = self._ledger.create_accrual_plan_from_document(
                AccrualPlanScanCreate(
                    party_id=details.party_id,
                    target_account_id=details.expense_account_id,
                    amount=details.amount,
                    bill_date=details.bill_date,
                    due_date=details.due_date,
                    direction="expense",
                    summary=details.summary,
                    external_reference=details.external_reference,
                ),
                document=document,
                mime=PDF_MIME,
                extension="pdf",
            )
        except LedgerError:
            self._delete(capture_id)
            raise

        settlement_entry_id: int | None = None
        if details.payment_kind == "cash":
            try:
                settlement = self._ledger.record_settlement(
                    SettlementWrite(
                        party_id=details.party_id,
                        settlement_type="payment",
                        event_date=details.bill_date,
                        amount=details.amount,
                        cash_account_id=details.cash_account_id,
                        allocations=[
                            SettlementAllocationIn(
                                obligation_id=bill.obligation.id, amount=details.amount,
                            )
                        ],
                    )
                )
            except LedgerError as exc:
                # The Bill is already posted: keep the Capture, with the reason, so a retry
                # of the same client_id can't post it a second time.
                self._mark_post_failed(capture_id, bill.plan.id, bill.source_entry_id, str(exc))
                return self.get(capture_id), True
            settlement_entry_id = settlement.entry_id

        self._mark_posted(capture_id, bill.plan.id, bill.source_entry_id, settlement_entry_id)
        return self.get(capture_id), True

    def get(self, capture_id: int) -> CaptureOut:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(f"SELECT {_COLUMNS} FROM captures WHERE id = %s", (capture_id,))
                row = cur.fetchone()
        assert row is not None
        return CaptureOut.model_validate(row)

    def statuses_for_uploader(
        self, client_ids: list[UUID], uploader: Actor,
    ) -> list[CaptureStatusOut]:
        """Statuses of the given Captures, only those uploaded with ``uploader``'s User's keys."""
        if not client_ids:
            return []
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT client_id, status, review_reasons
                    FROM captures
                    WHERE client_id = ANY(%s) AND uploaded_by = %s
                    ORDER BY id
                    """,
                    (client_ids, uploader.username),
                )
                rows = cur.fetchall()
        return [CaptureStatusOut.model_validate(r) for r in rows]

    def _get_by_client_id(self, client_id: UUID) -> CaptureOut | None:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(f"SELECT {_COLUMNS} FROM captures WHERE client_id = %s", (client_id,))
                row = cur.fetchone()
        return CaptureOut.model_validate(row) if row else None

    @staticmethod
    def _for_uploader(capture: CaptureOut, client_id: UUID, uploader: Actor) -> CaptureOut:
        if capture.uploaded_by != uploader.username:
            raise CaptureOwnedByAnotherUserError(
                f"capture client_id {client_id} was uploaded by another user"
            )
        return capture

    def _validate(self, details: CaptureDetails) -> None:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                if details.party_id is None:
                    name = details.party_name or "(none)"
                    raise LedgerValidationError(
                        f'capture client_id {details.client_id} names party "{name}" without a '
                        "party id; pick an existing party"
                    )
                cur.execute("SELECT name, is_active FROM parties WHERE id = %s", (details.party_id,))
                party = cur.fetchone()
                if party is None:
                    raise LedgerValidationError(f"party {details.party_id} not found")
                if not party["is_active"]:
                    raise LedgerValidationError(
                        f'party "{party["name"]}" (id={details.party_id}) is inactive'
                    )
                self._check_account(cur, details.expense_account_id, "expense", "expense account")
                if details.payment_kind == "cash":
                    if details.cash_account_id is None:
                        raise LedgerValidationError(
                            f"cash account is required for payment kind cash "
                            f"(capture {details.client_id})"
                        )
                    self._check_account(cur, details.cash_account_id, "asset", "cash account")

    @staticmethod
    def _check_account(cur, account_id: int, account_type: str, label: str) -> None:
        cur.execute("SELECT name, type, is_active FROM accounts WHERE id = %s", (account_id,))
        row = cur.fetchone()
        if row is None:
            raise LedgerValidationError(f"{label} {account_id} not found")
        if not row["is_active"]:
            raise LedgerValidationError(f'{label} "{row["name"]}" (id={account_id}) is inactive')
        if row["type"] != account_type:
            raise LedgerValidationError(
                f'{label} "{row["name"]}" (id={account_id}) is type {row["type"]}; '
                f"expected {account_type}"
            )

    def _insert(self, details: CaptureDetails, document: bytes, uploader: Actor) -> int:
        with self._connection_factory() as conn:
            with conn.transaction():
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute(
                        """
                        INSERT INTO captures (
                          client_id, party_id, party_name, expense_account_id, amount, bill_date,
                          due_date, summary, external_reference, payment_kind, cash_account_id,
                          captured_at, document, mime_type, page_count, status,
                          uploaded_by, uploaded_via
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                'pending_review', %s, %s)
                        RETURNING id
                        """,
                        (
                            details.client_id, details.party_id, details.party_name,
                            details.expense_account_id, details.amount, details.bill_date,
                            details.due_date, details.summary, details.external_reference,
                            details.payment_kind, details.cash_account_id, details.captured_at,
                            document, PDF_MIME, details.page_count, uploader.username,
                            uploader.via,
                        ),
                    )
                    return int(cur.fetchone()["id"])

    def _mark_posted(
        self, capture_id: int, plan_id: int, entry_id: int, settlement_entry_id: int | None,
    ) -> None:
        with self._connection_factory() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE captures
                    SET status = 'posted', document = NULL, review_reasons = '[]'::jsonb,
                        accrual_plan_id = %s, journal_entry_id = %s, settlement_entry_id = %s
                    WHERE id = %s
                    """,
                    (plan_id, entry_id, settlement_entry_id, capture_id),
                )

    def _mark_post_failed(self, capture_id: int, plan_id: int, entry_id: int, message: str) -> None:
        reasons = [{"code": "post_failed", "message": message}]
        with self._connection_factory() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE captures
                    SET review_reasons = %s, accrual_plan_id = %s, journal_entry_id = %s
                    WHERE id = %s
                    """,
                    (Jsonb(reasons), plan_id, entry_id, capture_id),
                )

    def _delete(self, capture_id: int) -> None:
        with self._connection_factory() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM captures WHERE id = %s", (capture_id,))
