"""Capture storage and posting (#364).

An upload is stored as a Capture first (ADR-0006), then posted as a Bill through the same
domain operation the desktop scan-a-bill flow uses, supplied with the phone's PDF instead of
a scan. The ``LedgerService`` handed in already acts as the request's Actor, so the Bill and
the Capture are attributed to the API key's User and key name.

Anything doubtful (``review.py``) leaves the Capture in ``pending_review`` with every reason
recorded; nothing is posted. The upload still succeeds, so no Bill is lost.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import date
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from psycopg import errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from tallybadger.audit import Actor, audit_columns_sql
from tallybadger.captures.models import (
    CaptureDetailOut, CaptureDetails, CaptureListOut, CaptureOut, CaptureStatus, CaptureStatusOut,
    CaptureUpdate, ReviewReason,
)
from tallybadger.captures.review import Assessment, CaptureReviewRules
from tallybadger.ledger.models import AccrualPlanScanCreate, AccrualPlanScanResult, SettlementAllocationIn, SettlementWrite
from tallybadger.ledger.service import (
    LedgerConflictError,
    LedgerNotFoundError,
    LedgerService,
    LedgerValidationError,
)
from tallybadger.scanner.filename import build_accrual_scan_filename

PDF_MIME = "application/pdf"
PENDING: CaptureStatus = "pending_review"
# Who ``not_permitted`` is judged on, as the review rules' message names them.
UPLOADER_SUBJECT = "the API key's User's Role"
REVIEWER_SUBJECT = "the reviewer"

logger = logging.getLogger(__name__)

# Advisory-lock key base: one lock per Capture while a reviewer resolves it.
_LOCK_BASE = 0x366_0000_0000

_COLUMNS = f"""
    id, client_id, status, review_reasons, party_id, party_name, expense_account_id, amount,
    bill_date, due_date, summary, external_reference, payment_kind, cash_account_id,
    captured_at, mime_type, page_count, (document IS NOT NULL) AS has_document,
    accrual_plan_id, journal_entry_id, settlement_entry_id, merged_entry_id,
    uploaded_by, uploaded_via, discard_reason, reviewed_by, reviewed_via, {audit_columns_sql()}
"""


class CaptureOwnedByAnotherUserError(LedgerConflictError):
    """The ``client_id`` was uploaded with another User's key."""


class CaptureNotPendingError(LedgerConflictError):
    """Only a Capture waiting in review can be edited, posted, merged or discarded."""


class CaptureBlockedError(LedgerValidationError):
    """A Capture can't be posted because of review reasons that are still in force."""


class _Posting(Protocol):
    """The entered details posting reads; ``CaptureDetails`` and ``CaptureOut`` both fit."""

    party_id: int | None
    expense_account_id: int
    amount: Decimal
    bill_date: date
    due_date: date | None
    summary: str
    external_reference: str | None
    payment_kind: str
    cash_account_id: int | None


class CaptureService:
    def __init__(
        self,
        ledger: LedgerService,
        connection_factory: Callable[[], AbstractContextManager],
    ) -> None:
        self._ledger = ledger
        self._connection_factory = connection_factory
        self._rules = CaptureReviewRules(connection_factory)

    def upload(
        self, details: CaptureDetails, document: bytes, uploader: Actor,
        role_permissions: frozenset[str],
    ) -> tuple[CaptureOut, bool]:
        """Store a Capture, then post it or leave it in review; returns it and whether this call created it.

        ``role_permissions`` is what the uploading User's Role grants (not the key's own).
        """
        existing = self._get_by_client_id(details.client_id)
        if existing is not None:
            return self._for_uploader(existing, details.client_id, uploader), False

        assessment = self._rules.assess(details, role_permissions, subject=UPLOADER_SUBJECT)
        try:
            # One transaction: the row is invisible to reviewers until the Bill is posted with it.
            with self._transaction() as tx:
                capture_id = tx._insert(details, document, uploader, assessment)
                if not assessment.reasons:
                    tx._post_or_record_failure(capture_id, details, document, reviewer=None)
        except errors.UniqueViolation:
            # A concurrent retry of the same upload won the insert.
            existing = self._get_by_client_id(details.client_id)
            assert existing is not None
            return self._for_uploader(existing, details.client_id, uploader), False
        return self.get(capture_id), True

    def get(self, capture_id: int) -> CaptureOut:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(f"SELECT {_COLUMNS} FROM captures WHERE id = %s", (capture_id,))
                row = cur.fetchone()
        if row is None:
            raise LedgerNotFoundError(f"capture {capture_id} not found")
        return CaptureOut.model_validate(row)

    def list_captures(self, status: CaptureStatus | None, limit: int) -> CaptureListOut:
        """Captures with ``status`` (any when None), newest first, and how many are pending in all."""
        where, params = ("WHERE status = %s", (status,)) if status else ("", ())
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    f"SELECT {_COLUMNS} FROM captures {where} ORDER BY id DESC LIMIT %s",
                    (*params, limit),
                )
                rows = cur.fetchall()
                cur.execute("SELECT COUNT(*) AS n FROM captures WHERE status = %s", (PENDING,))
                pending = int(cur.fetchone()["n"])
        return CaptureListOut(
            captures=[CaptureOut.model_validate(r) for r in rows], pending_count=pending,
        )

    def get_detail(self, capture_id: int) -> CaptureDetailOut:
        """A Capture with the existing entries it may duplicate, matched against the books as they are now."""
        capture = self.get(capture_id)
        matches = []
        if capture.status == PENDING and capture.party_id is not None:
            matches = self._rules.possible_duplicates(
                capture.party_id, capture.amount, capture.bill_date,
            )
        return CaptureDetailOut(**capture.model_dump(), duplicate_matches=matches)

    def get_document(self, capture_id: int) -> bytes:
        """The Capture's PDF; only a pending Capture still has one."""
        capture = self.get(capture_id)
        document = self._document(capture_id)
        if document is None:
            raise LedgerNotFoundError(
                f"capture {capture_id} has no document: it is {capture.status}"
            )
        return document

    def update(
        self, capture_id: int, changes: CaptureUpdate, permissions: frozenset[str],
    ) -> CaptureOut:
        """Edit a pending Capture's details and recompute its review reasons.

        ``permissions`` is what the reviewer may do: ``not_permitted`` is judged on them.
        """
        with self._resolving(capture_id) as (tx, capture):
            edited = capture.model_copy(update=changes.model_dump(exclude_unset=True))
            assessment = tx._rules.assess(edited, permissions, subject=REVIEWER_SUBJECT)
            if edited.party_id is not None and assessment.known_party_id is None:
                raise LedgerValidationError(f"party {edited.party_id} not found")
            if edited.cash_account_id is not None and assessment.known_cash_account_id is None:
                raise LedgerValidationError(f"cash account {edited.cash_account_id} not found")
            with tx._connection_factory() as conn:
                conn.execute(
                    """
                    UPDATE captures
                    SET party_id = %s, party_name = %s, expense_account_id = %s, amount = %s,
                        bill_date = %s, due_date = %s, summary = %s, external_reference = %s,
                        payment_kind = %s, cash_account_id = %s, review_reasons = %s
                    WHERE id = %s
                    """,
                    (
                        edited.party_id, edited.party_name, edited.expense_account_id,
                        edited.amount, edited.bill_date, edited.due_date, edited.summary,
                        edited.external_reference, edited.payment_kind, edited.cash_account_id,
                        _reasons_json(assessment.reasons), capture_id,
                    ),
                )
        return self.get(capture_id)

    def post(
        self, capture_id: int, reviewer: Actor, permissions: frozenset[str], *, duplicates_seen: bool,
    ) -> CaptureOut:
        """Post a pending Capture as a Bill, attributed to ``reviewer`` (the ledger acts as them).

        The review rules run again against the books as they are now. Anything they find blocks
        posting, except a possible duplicate when the reviewer has ``duplicates_seen``. The Bill,
        its cash settlement and the Capture's update are one transaction; if posting fails the
        Bill is rolled back and the Capture records why.
        """
        failure: str | None = None
        blocking: list[ReviewReason] = []
        with self._resolving(capture_id) as (tx, capture):
            assessment = tx._rules.assess(capture, permissions, subject=REVIEWER_SUBJECT)
            tx._set_reasons(capture_id, assessment.reasons)
            blocking = [
                r for r in assessment.reasons
                if not (r.code == "possible_duplicate" and duplicates_seen)
            ]
            if not blocking:
                document = tx._document(capture_id)
                assert document is not None  # a pending Capture always holds its document
                failure = tx._post_or_record_failure(
                    capture_id, capture, document, reviewer=reviewer,
                )
        # Raised after the transaction commits, so the refreshed reasons are kept.
        if blocking:
            raise CaptureBlockedError(
                f"capture {capture_id} cannot be posted: "
                + "; ".join(f"{r.code}: {r.message}" for r in blocking)
            )
        if failure is not None:
            raise LedgerValidationError(f"capture {capture_id} could not be posted: {failure}")
        return self.get(capture_id)

    def merge(self, capture_id: int, journal_entry_id: int, reviewer: Actor) -> CaptureOut:
        """Attach a pending Capture's document to an existing journal entry, leaving its lines alone.

        The Capture is recorded as ``posted`` with ``merged_entry_id`` set and no Bill of its own,
        in the same transaction as the attachment.
        """
        with self._resolving(capture_id) as (tx, capture):
            document = tx._document(capture_id)
            assert document is not None
            filename = build_accrual_scan_filename(
                entry_date=capture.bill_date, party_name=tx._party_label(capture),
                summary=capture.summary, extension="pdf",
            )
            tx._ledger.add_journal_entry_attachment(
                journal_entry_id, file_bytes=document, upload_filename=filename,
                summary=capture.summary, external_reference=capture.external_reference,
            )
            tx._finish(capture_id, "posted", reviewer, merged_entry_id=journal_entry_id)
        return self.get(capture_id)

    def discard(self, capture_id: int, reason: str | None, reviewer: Actor) -> CaptureOut:
        with self._resolving(capture_id) as (tx, _):
            tx._finish(capture_id, "discarded", reviewer, discard_reason=reason)
        return self.get(capture_id)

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

    @contextmanager
    def _transaction(self) -> Iterator[CaptureService]:
        """One database transaction: a copy of this service whose Capture and ledger writes all share it.

        It commits when the block ends and rolls everything back if the block raises.
        """
        with self._connection_factory() as conn:
            with conn.transaction():
                yield self._on(conn)

    def _on(self, conn) -> CaptureService:
        bound = copy.copy(self)
        bound._connection_factory = lambda: _borrowed(conn)
        bound._ledger = self._ledger.on_connection(conn)
        bound._rules = CaptureReviewRules(bound._connection_factory)
        return bound

    @contextmanager
    def _resolving(self, capture_id: int) -> Iterator[tuple[CaptureService, CaptureOut]]:
        """Resolve a pending Capture in one transaction, holding its lock so concurrent resolutions fail.

        Yields the transaction's service and the Capture; everything written through it commits
        together when the block ends, or not at all if it raises.
        """
        with self._transaction() as tx:
            with tx._connection_factory() as conn:
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute(
                        "SELECT pg_try_advisory_xact_lock(%s) AS locked", (_LOCK_BASE + capture_id,),
                    )
                    locked = cur.fetchone()["locked"]
            capture = tx.get(capture_id)
            if not locked:
                raise CaptureNotPendingError(f"capture {capture_id} is being resolved by someone else")
            if capture.status != PENDING:
                raise CaptureNotPendingError(
                    f"capture {capture_id} is {capture.status}, not {PENDING}"
                )
            yield tx, capture

    def _document(self, capture_id: int) -> bytes | None:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT document FROM captures WHERE id = %s", (capture_id,))
                row = cur.fetchone()
        if row is None or row["document"] is None:
            return None
        return bytes(row["document"])

    def _party_label(self, capture: CaptureOut) -> str:
        if capture.party_id is not None:
            with self._connection_factory() as conn:
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute("SELECT name FROM parties WHERE id = %s", (capture.party_id,))
                    row = cur.fetchone()
            if row is not None:
                return str(row["name"])
        return capture.party_name or ""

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

    def _insert(
        self, details: CaptureDetails, document: bytes, uploader: Actor, assessment: Assessment,
    ) -> int:
        with self._connection_factory() as conn:
            with conn.transaction():
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute(
                        """
                        INSERT INTO captures (
                          client_id, party_id, party_name, expense_account_id, amount, bill_date,
                          due_date, summary, external_reference, payment_kind, cash_account_id,
                          captured_at, document, mime_type, page_count, status,
                          uploaded_by, uploaded_via, review_reasons
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                'pending_review', %s, %s, %s)
                        RETURNING id
                        """,
                        (
                            details.client_id, assessment.known_party_id, details.party_name,
                            details.expense_account_id, details.amount, details.bill_date,
                            details.due_date, details.summary, details.external_reference,
                            details.payment_kind, assessment.known_cash_account_id,
                            details.captured_at, document, PDF_MIME, details.page_count,
                            uploader.username, uploader.via,
                            _reasons_json(assessment.reasons),
                        ),
                    )
                    return int(cur.fetchone()["id"])

    def _post_or_record_failure(
        self, capture_id: int, fields: _Posting, document: bytes, *, reviewer: Actor | None,
    ) -> str | None:
        """Post the Bill (and its cash settlement) and mark the Capture posted; returns None on success.

        Call inside a transaction. The Bill and settlement are posted in a savepoint, so a failure
        undoes both: the Capture is kept in review with a ``post_failed`` reason and the message is
        returned. No Bill is lost and none is left half-posted.
        """
        try:
            with self._connection_factory() as conn:
                with conn.transaction():
                    bill = self._ledger.create_accrual_plan_from_document(
                        AccrualPlanScanCreate(
                            party_id=fields.party_id,
                            target_account_id=fields.expense_account_id,
                            amount=fields.amount,
                            bill_date=fields.bill_date,
                            due_date=fields.due_date,
                            direction="expense",
                            summary=fields.summary,
                            external_reference=fields.external_reference,
                        ),
                        document=document,
                        mime=PDF_MIME,
                        extension="pdf",
                    )
                    settlement_entry_id = self._settle_in_cash(bill, fields)
        except Exception as exc:  # keep the Capture for review rather than lose the Bill
            logger.exception("Posting capture %s failed", capture_id)
            message = _failure_message(exc)
            self._set_reasons(capture_id, [ReviewReason(code="post_failed", message=message)])
            return message
        self._finish(
            capture_id, "posted", reviewer, accrual_plan_id=bill.plan.id,
            journal_entry_id=bill.source_entry_id, settlement_entry_id=settlement_entry_id,
        )
        return None

    def _settle_in_cash(self, bill: AccrualPlanScanResult, fields: _Posting) -> int | None:
        if fields.payment_kind != "cash":
            return None
        settlement = self._ledger.record_settlement(
            SettlementWrite(
                party_id=fields.party_id,
                settlement_type="payment",
                event_date=fields.bill_date,
                amount=fields.amount,
                cash_account_id=fields.cash_account_id,
                allocations=[
                    SettlementAllocationIn(obligation_id=bill.obligation.id, amount=fields.amount)
                ],
            )
        )
        return settlement.entry_id

    def _finish(
        self, capture_id: int, status: CaptureStatus, reviewer: Actor | None, *,
        accrual_plan_id: int | None = None, journal_entry_id: int | None = None,
        settlement_entry_id: int | None = None, merged_entry_id: int | None = None,
        discard_reason: str | None = None,
    ) -> None:
        """Resolve a Capture: set its final ``status`` and results, clear its reasons, drop its document."""
        with self._connection_factory() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE captures
                    SET status = %s, document = NULL, review_reasons = '[]'::jsonb,
                        reviewed_by = %s, reviewed_via = %s,
                        accrual_plan_id = %s, journal_entry_id = %s, settlement_entry_id = %s,
                        merged_entry_id = %s, discard_reason = %s
                    WHERE id = %s
                    """,
                    (
                        status, reviewer.username if reviewer else None,
                        reviewer.via if reviewer else None,
                        accrual_plan_id, journal_entry_id, settlement_entry_id,
                        merged_entry_id, discard_reason, capture_id,
                    ),
                )

    def _set_reasons(self, capture_id: int, reasons: list[ReviewReason]) -> None:
        with self._connection_factory() as conn:
            with conn.transaction():
                conn.execute(
                    "UPDATE captures SET review_reasons = %s WHERE id = %s",
                    (_reasons_json(reasons), capture_id),
                )


@contextmanager
def _borrowed(conn) -> Iterator:
    yield conn


def _reasons_json(reasons: list[ReviewReason]) -> Jsonb:
    return Jsonb([r.model_dump(mode="json") for r in reasons])


def _failure_message(exc: Exception) -> str:
    return str(exc) or exc.__class__.__name__
