from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from datetime import date, timedelta
from typing import Any, Literal
import os
import re
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from decimal import Decimal

from psycopg import errors
from psycopg.rows import dict_row

from tallybadger.audit import AUDIT_COLUMNS, ActsAs, audit_columns_sql
from tallybadger.attachments.mime_detect import detect_attachment_mime
from tallybadger.core.config import get_settings
from tallybadger.db import get_connection
from tallybadger.ledger.income_expense_report import (
    INCOME_EXPENSE_CURRENCY_LABEL,
    natural_pl_total_for_account_type,
)
from tallybadger.ledger.account_statement_report import (
    AccountStatementNotFoundError,
    AccountStatementValidationError,
    build_account_statement_report,
)
from tallybadger.ledger.balance_sheet_report import (
    BALANCE_SHEET_CURRENCY_LABEL,
    natural_balance_sheet_total_for_account_type,
)
from tallybadger.ledger.schedule import DateIncrement, generate_schedule, roll_forward_weekend, safe_day
from tallybadger.ledger.journal_settlement_preview import build_journal_entry_settlement_preview
from tallybadger.ledger.settlement_utils import (
    accrual_plan_bridge_account_id,
    is_early_payment_obligation,
    is_early_receipt_obligation,
    payment_bridge_account_id,
    receipt_bridge_account_id,
)
from tallybadger.scanner.backend import ScanBackend, ScanSettings, get_scan_backend
from tallybadger.scanner.errors import ScannerError
from tallybadger.scanner.filename import (
    build_accrual_scan_filename,
    build_accrual_scan_plan_name,
    build_journal_entry_scan_filename,
)
from tallybadger.ledger.models import (
    AccountCreate,
    AccountOut,
    AccountLedgerLineOut,
    AccountStatementReportOut,
    AccountUpdate,
    AccrualDirection,
    LoanEntryKind,
    AccrualObligationOut,
    AccrualPlanCreate,
    AccrualPlanScanCreate,
    AccrualPlanScanResult,
    AccrualPlanDetailResponse,
    AccrualPlanListFilterOptions,
    AccrualPlanListResponse,
    AccrualPlanOut,
    AccrualPlanSummaryRollups,
    AccrualPlanSettlementStatus,
    AccrualPreviewItem,
    BalanceSheetAccountRowOut,
    BalanceSheetBalanceCheckOut,
    BalanceSheetPeriodEcho,
    BalanceSheetReportOut,
    BalanceSheetSectionOut,
    ChequeCreate,
    ChequeFilterOption,
    ChequeFilterOptionsResponse,
    ChequeOut,
    ChequeSeriesCreate,
    ChequeSeriesPreviewOut,
    ChequeSeriesPreviewRow,
    ChequeUpdate,
    IncomeExpenseAccountRowOut,
    IncomeExpensePeriodEcho,
    IncomeExpenseReportOut,
    ImportBatchListItem,
    LedgerSettingsOut,
    LedgerSettingsUpdate,
    ObligationStatusUpdate,
    PartyCreate,
    PartyOut,
    PartyUpdate,
    SettlementOut,
    SettlementWrite,
    JournalEntryAttachmentOut,
    JournalEntryOut,
    JournalEntrySettlementAllocationOut,
    JournalEntryListItem,
    JournalEntryReviewMessageOut,
    JournalEntrySettlementPreviewOut,
    JournalEntryWrite,
    JournalLineIn,
    JournalLineOut,
)

class LedgerError(Exception):
    """Base ledger service error."""


class LedgerValidationError(LedgerError):
    """Raised when business invariants are violated."""


def _journal_balance_db_error_message(exc: errors.RaiseException) -> str | None:
    """Return API-facing text when ``exc`` is a journal balance constraint trigger failure."""
    diag = exc.diag
    msg = (diag.message_primary if diag and diag.message_primary else str(exc)).strip()
    if msg.startswith("journal entry requires at least two lines"):
        return msg
    if msg.startswith("journal entry is not balanced"):
        return msg
    return None


def _reraise_journal_balance_db_error(exc: BaseException) -> None:
    """Map deferrable balance trigger failures to ``LedgerValidationError``; re-raise otherwise."""
    if isinstance(exc, errors.RaiseException):
        msg = _journal_balance_db_error_message(exc)
        if msg is not None:
            raise LedgerValidationError(msg) from exc
    raise exc


def _reraise_ledger_journal_db_error(exc: BaseException) -> None:
    """Map journal-related DB errors (balance triggers, FK) to ledger service errors."""
    if isinstance(exc, errors.RaiseException):
        _reraise_journal_balance_db_error(exc)
    if isinstance(exc, errors.ForeignKeyViolation):
        raise LedgerValidationError("journal line references unknown account") from exc
    raise exc


class LedgerSettingsValidationError(LedgerValidationError):
    """Raised when PATCH /ledger-settings account fields fail validation."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("; ".join(errors))


class ScannerIntegrationError(LedgerError):
    """Raised when server-side scanning fails."""


def _coerce_new_review_messages(payload: JournalEntryWrite) -> list[str]:
    out: list[str] = []
    for item in payload.review_messages:
        s = str(item).strip()
        if s:
            out.append(s)
    return out


def _validate_review_request(payload: JournalEntryWrite, existing_message_count: int) -> None:
    new_msgs = _coerce_new_review_messages(payload)
    if payload.requires_review and not new_msgs and existing_message_count == 0:
        raise LedgerValidationError(
            "Flagging an entry for review requires at least one review message.",
        )


JOURNAL_LIST_SPLIT_LABEL = "-- Split --"
JOURNAL_LIST_NO_PARTY_LABEL = "—"

_LEDGER_SETTLEMENT_ROLE_FIELDS: tuple[tuple[str, str], ...] = (
    ("accounts_receivable_account_id", "Accounts receivable"),
    ("accounts_payable_account_id", "Accounts payable"),
    ("unearned_revenue_account_id", "Unearned revenue"),
    ("prepaid_expenses_account_id", "Prepaid expenses"),
    ("unallocated_debits_account_id", "Unallocated debits (default debit side)"),
    ("unallocated_credits_account_id", "Unallocated credits (default credit side)"),
)

# Per-entry list amount (debits when positive lines exist; else credit magnitude).
JOURNAL_ENTRY_LIST_AMOUNT_EXPR = (
    "(SELECT CASE "
    "WHEN COALESCE(SUM(amount) FILTER (WHERE amount > 0), 0) > 0 "
    "THEN COALESCE(SUM(amount) FILTER (WHERE amount > 0), 0) "
    "ELSE COALESCE(-SUM(amount) FILTER (WHERE amount < 0), 0) "
    "END FROM journal_lines WHERE entry_id = je.id)"
)

JOURNAL_ENTRY_PARTY_LABELS_EXPR = (
    "COALESCE("
    "(SELECT string_agg(party_name, ', ' ORDER BY first_jl_id) "
    "FROM ("
    "SELECT p.name AS party_name, MIN(jl.id) AS first_jl_id "
    "FROM journal_lines jl "
    "INNER JOIN parties p ON p.id = jl.party_id "
    "WHERE jl.entry_id = je.id "
    "GROUP BY p.name"
    ") parties_ordered), "
    f"'{JOURNAL_LIST_NO_PARTY_LABEL}')"
)

JOURNAL_ENTRY_DEBIT_LABEL_EXPR = (
    "CASE "
    "WHEN (SELECT COUNT(*) FROM journal_lines jl "
    "WHERE jl.entry_id = je.id AND jl.amount > 0) = 1 "
    "THEN ("
    "SELECT TRIM(a.name) FROM journal_lines jl "
    "JOIN accounts a ON a.id = jl.account_id "
    "WHERE jl.entry_id = je.id AND jl.amount > 0 LIMIT 1"
    ") "
    f"WHEN (SELECT COUNT(*) FROM journal_lines jl "
    f"WHERE jl.entry_id = je.id AND jl.amount > 0) > 1 "
    f"THEN '{JOURNAL_LIST_SPLIT_LABEL}' "
    f"ELSE '{JOURNAL_LIST_NO_PARTY_LABEL}' END"
)

JOURNAL_ENTRY_CREDIT_LABEL_EXPR = (
    "CASE "
    "WHEN (SELECT COUNT(*) FROM journal_lines jl "
    "WHERE jl.entry_id = je.id AND jl.amount < 0) = 1 "
    "THEN ("
    "SELECT TRIM(a.name) FROM journal_lines jl "
    "JOIN accounts a ON a.id = jl.account_id "
    "WHERE jl.entry_id = je.id AND jl.amount < 0 LIMIT 1"
    ") "
    f"WHEN (SELECT COUNT(*) FROM journal_lines jl "
    f"WHERE jl.entry_id = je.id AND jl.amount < 0) > 1 "
    f"THEN '{JOURNAL_LIST_SPLIT_LABEL}' "
    f"ELSE '{JOURNAL_LIST_NO_PARTY_LABEL}' END"
)


def _normalize_party_match_patterns(patterns: list[str]) -> list[str]:
    out: list[str] = []
    for raw in patterns:
        pat = raw.strip()
        if not pat:
            continue
        try:
            re.compile(pat)
        except re.error as exc:
            raise LedgerValidationError(f"invalid regex pattern: {exc}") from exc
        out.append(pat)
    return out


def _validate_party_default_accounts(
    cur,
    *,
    role: str,
    revenue_id: int | None,
    expense_id: int | None,
    require_active_revenue: bool = True,
    require_active_expense: bool = True,
) -> None:
    if revenue_id is not None and role not in ("customer", "both"):
        raise LedgerValidationError(
            "default revenue account is only allowed when party role is customer or both",
        )
    if expense_id is not None and role not in ("vendor", "both"):
        raise LedgerValidationError(
            "default expense account is only allowed when party role is vendor or both",
        )
    if revenue_id is not None:
        cur.execute(
            "SELECT name, type, is_active FROM accounts WHERE id = %s",
            (revenue_id,),
        )
        row = cur.fetchone()
        if row is None:
            raise LedgerValidationError("default revenue/equity account not found")
        if require_active_revenue and not row["is_active"]:
            raise LedgerValidationError("default revenue/equity account must be active")
        if row["type"] not in ("revenue", "equity"):
            raise LedgerValidationError(
                "default revenue/equity account must have account type revenue or equity",
            )
    if expense_id is not None:
        cur.execute(
            "SELECT name, type, is_active FROM accounts WHERE id = %s",
            (expense_id,),
        )
        row = cur.fetchone()
        if row is None:
            raise LedgerValidationError("default expense account not found")
        if require_active_expense and not row["is_active"]:
            raise LedgerValidationError("default expense account must be active")
        if row["type"] != "expense":
            raise LedgerValidationError("default expense account must have account type expense")


def _row_to_party_out(row: dict[str, object]) -> PartyOut:
    mp = row.get("match_patterns")
    if mp is None:
        patterns: list[str] = []
    elif isinstance(mp, list):
        patterns = [str(x) for x in mp]
    else:
        patterns = [str(x) for x in list(mp)]  # type: ignore[arg-type]
    payload = {
        **{k: v for k, v in row.items() if k != "match_patterns"},
        "match_patterns": patterns,
    }
    return PartyOut.model_validate(payload)


def _party_out_by_id(cur, party_id: int) -> PartyOut | None:
    cur.execute(
        """
        SELECT p.id, p.name, p.role, p.is_active, p.subtype,
               p.default_revenue_account_id, p.default_expense_account_id,
               ra.name AS default_revenue_account_name,
               ea.name AS default_expense_account_name,
               p.created_by, p.created_via, p.created_at, p.updated_by, p.updated_via, p.updated_at,
               COALESCE(
                 (SELECT json_agg(pm.pattern ORDER BY pm.sort_order, pm.id)
                  FROM party_match_patterns pm WHERE pm.party_id = p.id),
                 '[]'::json
               ) AS match_patterns
        FROM parties p
        LEFT JOIN accounts ra ON ra.id = p.default_revenue_account_id
        LEFT JOIN accounts ea ON ea.id = p.default_expense_account_id
        WHERE p.id = %s
        """,
        (party_id,),
    )
    row = cur.fetchone()
    if not row:
        return None
    return _row_to_party_out(row)


def _replace_party_patterns(cur, party_id: int, patterns: list[str]) -> None:
    cur.execute("DELETE FROM party_match_patterns WHERE party_id = %s", (party_id,))
    for i, pat in enumerate(patterns):
        cur.execute(
            """
            INSERT INTO party_match_patterns (party_id, pattern, sort_order)
            VALUES (%s, %s, %s)
            """,
            (party_id, pat, i),
        )


def labels_and_amount_for_journal_list_lines(
    lines: list[tuple[Decimal, str]],
) -> tuple[str, str, Decimal]:
    """Build debit column, credit column, and display amount from signed lines (+ debit, − credit)."""
    for _amt, name in lines:
        stripped = (name or "").strip()
        if not stripped:
            raise LedgerValidationError("journal line is missing account name for list display")

    debits = [(amt, name.strip()) for amt, name in lines if amt > 0]
    credits = [(amt, name.strip()) for amt, name in lines if amt < 0]
    if len(debits) == 1:
        debit_label = debits[0][1]
    elif len(debits) > 1:
        debit_label = JOURNAL_LIST_SPLIT_LABEL
    else:
        debit_label = "—"

    if len(credits) == 1:
        credit_label = credits[0][1]
    elif len(credits) > 1:
        credit_label = JOURNAL_LIST_SPLIT_LABEL
    else:
        credit_label = "—"

    debit_total = sum((amt for amt, _ in debits), Decimal("0"))
    if debit_total == 0 and credits:
        debit_total = sum((-amt for amt, _ in credits), Decimal("0"))
    return debit_label, credit_label, debit_total


class LedgerConflictError(LedgerError):
    """Raised on uniqueness conflicts."""


class LedgerNotFoundError(LedgerError):
    """Raised when a ledger record does not exist."""


class LedgerDuplicateImportContentError(LedgerError):
    """Another import batch already recorded this file hash; client may confirm and retry."""

    def __init__(self) -> None:
        super().__init__(
            "This CSV matches the content of a previously loaded import. "
            "Submit the import again with confirm_duplicate_content=true if you still want to post it.",
        )


class LedgerImportBasenameConflictError(LedgerError):
    """An active import batch already uses this basename (case-insensitive)."""

    def __init__(self) -> None:
        super().__init__(
            "An active import batch already uses this file name (ignoring case). "
            "Deactivate the earlier batch or rename the file, then try again.",
        )


class LedgerImportBatchEntryError(LedgerValidationError):
    """Raised when one journal in a CSV import batch fails validation or posting."""

    def __init__(self, entry_index: int, message: str) -> None:
        super().__init__(message)
        self.entry_index = entry_index


@dataclass(frozen=True)
class ImportBatchPostingContext:
    """Open import-batch transaction; post rows in file order so the DB reflects prior rows."""

    batch_id: int
    _service: "LedgerService"
    _conn: Any
    _cur: Any
    settings: dict[str, Any]

    def list_obligations_for_import_settlement(
        self,
        *,
        party_id: int,
        target_account_id: int,
        obligation_type: Literal["receivable", "payable"],
    ) -> list[AccrualObligationOut]:
        return self._service._list_obligations_for_import_settlement_cur(
            self._cur,
            party_id=party_id,
            target_account_id=target_account_id,
            obligation_type=obligation_type,
        )

    def insert_entry(self, payload: JournalEntryWrite) -> JournalEntryOut:
        self._service._validate_summary(payload.summary)
        self._service._validate_lines(payload.lines)
        _validate_review_request(payload, 0)
        entry_id = self._service._insert_import_batch_entry(
            self._cur,
            payload,
            batch_id=self.batch_id,
            settings=self.settings,
        )
        self._service._post_loan_interest(self._conn, self._service._entry_line_days(self._cur, [entry_id]))
        return self._service.get_entry(entry_id, conn=self._conn)


@dataclass(frozen=True)
class _PreparedDocumentAccrual:
    """A validated Bill from a document, ready to post: what ``_post_document_accrual`` writes."""

    party_name: str
    summary_clean: str
    plan_payload: AccrualPlanCreate
    preview: list


class LedgerService(ActsAs):
    def __init__(
        self,
        connection_factory: Callable[[], AbstractContextManager] = get_connection,
    ) -> None:
        self._connection_factory = connection_factory

    @property
    def connection_factory(self) -> Callable[[], AbstractContextManager]:
        """Opens the connections this service works on (acting as its Actor, when bound to one)."""
        return self._connection_factory

    def list_accounts(self) -> list[AccountOut]:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    f"""
                    SELECT id, name, type, is_active, {audit_columns_sql()}
                    FROM accounts
                    ORDER BY name ASC
                    """
                )
                rows = cur.fetchall()
        return [AccountOut.model_validate(row) for row in rows]

    def create_account(self, account: AccountCreate) -> AccountOut:
        with self._connection_factory() as conn:
            try:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        cur.execute(
                            f"""
                            INSERT INTO accounts (name, type, is_active)
                            VALUES (%s, %s, %s)
                            RETURNING id, name, type, is_active, {audit_columns_sql()}
                            """,
                            (account.name.strip(), account.type, account.is_active),
                        )
                        row = cur.fetchone()
            except errors.UniqueViolation as exc:
                raise LedgerConflictError("account name already exists") from exc
        return AccountOut.model_validate(row)

    _PARTY_LIST_SELECT = """
                    SELECT p.id, p.name, p.role, p.is_active, p.subtype,
                           p.default_revenue_account_id, p.default_expense_account_id,
                           ra.name AS default_revenue_account_name,
                           ea.name AS default_expense_account_name,
                           p.created_by, p.created_via, p.created_at, p.updated_by, p.updated_via, p.updated_at,
                           COALESCE(
                             (SELECT json_agg(pm.pattern ORDER BY pm.sort_order, pm.id)
                              FROM party_match_patterns pm WHERE pm.party_id = p.id),
                             '[]'::json
                           ) AS match_patterns
                    FROM parties p
                    LEFT JOIN accounts ra ON ra.id = p.default_revenue_account_id
                    LEFT JOIN accounts ea ON ea.id = p.default_expense_account_id
                    """

    _PARTY_SORT_FIELDS: frozenset[str] = frozenset({"name", "role", "subtype", "is_active"})

    _PARTY_SORT_SQL: dict[str, str] = {
        "name": "p.name",
        "role": "p.role",
        "subtype": "p.subtype",
        "is_active": "p.is_active",
    }

    @classmethod
    def _party_list_order_by(cls, sort_tokens: list[str] | None) -> str:
        if not sort_tokens:
            return "ORDER BY p.name ASC, p.id ASC"
        clauses: list[str] = []
        saw_id = False
        for token in sort_tokens:
            if ":" not in token:
                raise LedgerValidationError(
                    f"invalid sort token {token!r}; use field:asc or field:desc",
                )
            field, direction = token.rsplit(":", 1)
            if field not in cls._PARTY_SORT_FIELDS:
                raise LedgerValidationError(f"unknown sort field: {field}")
            if direction not in ("asc", "desc"):
                raise LedgerValidationError(
                    f"invalid sort direction for {field!r}; use asc or desc",
                )
            clauses.append(f"{cls._PARTY_SORT_SQL[field]} {direction.upper()}")
            if field == "id":
                saw_id = True
        if not saw_id:
            clauses.append("p.id ASC")
        return "ORDER BY " + ", ".join(clauses)

    def list_parties(
        self,
        *,
        name_pattern: str | None = None,
        is_active: bool | None = None,
        roles: list[str] | None = None,
        subtype_tokens: list[str] | None = None,
        sort_tokens: list[str] | None = None,
    ) -> list[PartyOut]:
        conditions: list[str] = []
        params: list[object] = []

        if name_pattern is not None:
            pattern = name_pattern.strip()
            if not pattern:
                raise LedgerValidationError("name pattern must be non-blank when provided")
            conditions.append("p.name ~* %s")
            params.append(pattern)

        if is_active is not None:
            conditions.append("p.is_active = %s")
            params.append(is_active)

        if roles:
            conditions.append("p.role = ANY(%s)")
            params.append(list(roles))

        if subtype_tokens:
            literal_subtypes: list[str] = []
            include_null_subtype = False
            for token in subtype_tokens:
                if token == "__null__":
                    include_null_subtype = True
                else:
                    literal_subtypes.append(token)
            subtype_parts: list[str] = []
            if literal_subtypes:
                subtype_parts.append("BTRIM(p.subtype) = ANY(%s)")
                params.append(literal_subtypes)
            if include_null_subtype:
                subtype_parts.append("(p.subtype IS NULL OR BTRIM(p.subtype) = '')")
            if subtype_parts:
                conditions.append(f"({' OR '.join(subtype_parts)})")

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        order_by = self._party_list_order_by(sort_tokens)

        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                try:
                    cur.execute(
                        f"""
                        {self._PARTY_LIST_SELECT}
                        {where_clause}
                        {order_by}
                        """,
                        params,
                    )
                except errors.InvalidRegularExpression as exc:
                    raise LedgerValidationError("name is not a valid regular expression") from exc
                rows = cur.fetchall()
        return [_row_to_party_out(row) for row in rows]

    def list_party_subtype_suggestions(self) -> list[str]:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT DISTINCT BTRIM(subtype) AS s
                    FROM parties
                    WHERE subtype IS NOT NULL AND BTRIM(subtype) <> ''
                    ORDER BY 1 ASC
                    """
                )
                return [str(r["s"]) for r in cur.fetchall()]

    def create_party(self, party: PartyCreate) -> PartyOut:
        patterns = _normalize_party_match_patterns(party.match_patterns)
        subtype = party.subtype.strip() if party.subtype and party.subtype.strip() else None
        with self._connection_factory() as conn:
            try:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        _validate_party_default_accounts(
                            cur,
                            role=party.role,
                            revenue_id=party.default_revenue_account_id,
                            expense_id=party.default_expense_account_id,
                        )
                        cur.execute(
                            """
                            INSERT INTO parties (
                                name, role, is_active, subtype,
                                default_revenue_account_id, default_expense_account_id
                            )
                            VALUES (%s, %s, %s, %s, %s, %s)
                            RETURNING id
                            """,
                            (
                                party.name.strip(),
                                party.role,
                                party.is_active,
                                subtype,
                                party.default_revenue_account_id,
                                party.default_expense_account_id,
                            ),
                        )
                        row = cur.fetchone()
                        assert row is not None
                        party_id = int(row["id"])
                        _replace_party_patterns(cur, party_id, patterns)
                        out = _party_out_by_id(cur, party_id)
            except errors.CheckViolation as exc:
                raise LedgerValidationError(
                    "party role is incompatible with default account columns",
                ) from exc
            except errors.UniqueViolation as exc:
                raise LedgerConflictError("party name already exists") from exc
        assert out is not None
        return out

    def update_party(self, party_id: int, payload: PartyUpdate) -> PartyOut:
        data = payload.model_dump(exclude_unset=True)
        if not data:
            raise LedgerValidationError("at least one party field must be updated")

        with self._connection_factory() as conn:
            try:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        cur.execute(
                            f"""
                            SELECT id, name, role, is_active, subtype,
                                   default_revenue_account_id, default_expense_account_id,
                                   {audit_columns_sql()}
                            FROM parties WHERE id = %s
                            """,
                            (party_id,),
                        )
                        current = cur.fetchone()
                        if not current:
                            raise LedgerNotFoundError(f"party {party_id} not found")

                        effective_role = data.get("role", current["role"])
                        effective_rev = current["default_revenue_account_id"]
                        if "default_revenue_account_id" in data:
                            effective_rev = data["default_revenue_account_id"]
                        effective_exp = current["default_expense_account_id"]
                        if "default_expense_account_id" in data:
                            effective_exp = data["default_expense_account_id"]

                        require_active_revenue = (
                            "default_revenue_account_id" in data
                            and data["default_revenue_account_id"] is not None
                            and data["default_revenue_account_id"]
                            != current["default_revenue_account_id"]
                        )
                        require_active_expense = (
                            "default_expense_account_id" in data
                            and data["default_expense_account_id"] is not None
                            and data["default_expense_account_id"]
                            != current["default_expense_account_id"]
                        )
                        _validate_party_default_accounts(
                            cur,
                            role=str(effective_role),
                            revenue_id=effective_rev,
                            expense_id=effective_exp,
                            require_active_revenue=require_active_revenue,
                            require_active_expense=require_active_expense,
                        )

                        updates: list[str] = []
                        params: list[object] = []
                        if "name" in data:
                            updates.append("name = %s")
                            params.append(str(data["name"]).strip())
                        if "role" in data:
                            updates.append("role = %s")
                            params.append(data["role"])
                        if "is_active" in data:
                            updates.append("is_active = %s")
                            params.append(data["is_active"])
                        if "subtype" in data:
                            updates.append("subtype = %s")
                            st = data["subtype"]
                            if st is None:
                                params.append(None)
                            else:
                                params.append(str(st).strip() or None)
                        if "default_revenue_account_id" in data:
                            updates.append("default_revenue_account_id = %s")
                            params.append(data["default_revenue_account_id"])
                        if "default_expense_account_id" in data:
                            updates.append("default_expense_account_id = %s")
                            params.append(data["default_expense_account_id"])

                        if updates:
                            params.append(party_id)
                            cur.execute(
                                f"""
                                UPDATE parties
                                SET {", ".join(updates)}, updated_at = NOW()
                                WHERE id = %s
                                """,
                                params,
                            )

                        if "match_patterns" in data:
                            raw_patterns = data["match_patterns"]
                            if raw_patterns is None:
                                raise LedgerValidationError("match_patterns cannot be null")
                            patterns = _normalize_party_match_patterns(list(raw_patterns))
                            _replace_party_patterns(cur, party_id, patterns)

                        out = _party_out_by_id(cur, party_id)
            except errors.CheckViolation as exc:
                raise LedgerValidationError(
                    "party role is incompatible with default account columns",
                ) from exc
            except errors.UniqueViolation as exc:
                raise LedgerConflictError("party name already exists") from exc

        assert out is not None
        return out

    def _assert_account_type_change_allowed(self, cur, account_id: int) -> None:
        """Raise LedgerConflictError on the first blocking reference (ordered checks)."""
        cur.execute(
            "SELECT 1 FROM journal_lines WHERE account_id = %s LIMIT 1",
            (account_id,),
        )
        if cur.fetchone():
            raise LedgerConflictError(
                "Cannot change account type: this account already has journal lines "
                "(the ledger has long memories; open a fresh account if you need a different hat).",
            )
        cur.execute(
            """
            SELECT 1 FROM cheques
            WHERE credit_account_id = %s OR debit_account_id = %s
            LIMIT 1
            """,
            (account_id, account_id),
        )
        if cur.fetchone():
            raise LedgerConflictError(
                "Cannot change account type: a cheque still references this account "
                "(no backstage costume swaps mid-performance).",
            )
        cur.execute(
            """
            SELECT 1 FROM ledger_settings
            WHERE id = 1
              AND (
                accounts_receivable_account_id = %s
                OR accounts_payable_account_id = %s
                OR unearned_revenue_account_id = %s
                OR prepaid_expenses_account_id = %s
                OR unallocated_debits_account_id = %s
                OR unallocated_credits_account_id = %s
                OR default_cheque_credit_account_id = %s
                OR default_cheque_debit_account_id = %s
                OR default_cash_account_id = %s
              )
            LIMIT 1
            """,
            (account_id,) * 9,
        )
        if cur.fetchone():
            raise LedgerConflictError(
                "Cannot change account type: ledger settings still point A/R, A/P, suspense, or cheque defaults here "
                "(re-point those dials first — no ghost routes).",
            )
        cur.execute(
            """
            SELECT 1 FROM parties
            WHERE default_revenue_account_id = %s OR default_expense_account_id = %s
            LIMIT 1
            """,
            (account_id, account_id),
        )
        if cur.fetchone():
            raise LedgerConflictError(
                "Cannot change account type: a party still defaults revenue or expense to this account "
                "(they've RSVP'd to this address).",
            )
        cur.execute(
            """
            SELECT 1 FROM accrual_plans WHERE target_account_id = %s
            UNION ALL
            SELECT 1
            FROM journal_lines jl
            INNER JOIN journal_entries je ON je.id = jl.entry_id
            WHERE jl.account_id = %s AND je.accrual_plan_id IS NOT NULL
            LIMIT 1
            """,
            (account_id, account_id),
        )
        if cur.fetchone():
            raise LedgerConflictError(
                "Cannot change account type: an accrual plan targets this account or a posted "
                "accrual journal entry uses it (the schedule won't let you swap lanes).",
            )
        cur.execute(
            "SELECT 1 FROM import_templates WHERE default_import_account_id = %s LIMIT 1",
            (account_id,),
        )
        if cur.fetchone():
            raise LedgerConflictError(
                "Cannot change account type: an import template still defaults to this account "
                "(teach the template new tricks first).",
            )
        cur.execute(
            """
            SELECT 1
            FROM settlement_allocations sa
            INNER JOIN journal_lines jl ON jl.entry_id = sa.entry_id
            WHERE jl.account_id = %s
            LIMIT 1
            """,
            (account_id,),
        )
        if cur.fetchone():
            raise LedgerConflictError(
                "Cannot change account type: settlement cash has been booked against this account "
                "(the till remembers every coin).",
            )

    @staticmethod
    def _settlement_roles_for_account(cur, account_id: int) -> list[str]:
        cur.execute(
            """
            SELECT accounts_receivable_account_id, accounts_payable_account_id,
                   unearned_revenue_account_id, prepaid_expenses_account_id,
                   unallocated_debits_account_id, unallocated_credits_account_id
            FROM ledger_settings
            WHERE id = 1
            """,
        )
        row = cur.fetchone()
        if not row:
            return []
        return [
            label
            for field, label in _LEDGER_SETTLEMENT_ROLE_FIELDS
            if row.get(field) == account_id
        ]

    @staticmethod
    def _assert_account_deactivation_allowed(cur, account_id: int, account_name: str) -> None:
        roles = LedgerService._settlement_roles_for_account(cur, account_id)
        if not roles:
            return
        if len(roles) == 1:
            raise LedgerConflictError(
                f'Cannot deactivate account "{account_name}" ({account_id}): '
                f'it is configured as Settlement role "{roles[0]}".'
            )
        role_list = ", ".join(f'"{role}"' for role in roles)
        raise LedgerConflictError(
            f'Cannot deactivate account "{account_name}" ({account_id}): '
            f"it is configured as settlement roles {role_list}."
        )

    def update_account(self, account_id: int, payload: AccountUpdate) -> AccountOut:
        if payload.name is None and payload.is_active is None and payload.type is None:
            raise LedgerValidationError("at least one account field must be updated")

        with self._connection_factory() as conn:
            try:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        cur.execute(
                            """
                            SELECT id, name, type, is_active
                            FROM accounts
                            WHERE id = %s
                            FOR UPDATE
                            """,
                            (account_id,),
                        )
                        current = cur.fetchone()
                        if not current:
                            raise LedgerNotFoundError(f"account {account_id} not found")

                        current_name = str(current["name"])
                        current_type = str(current["type"])
                        current_active = bool(current["is_active"])

                        new_name = current_name if payload.name is None else str(payload.name).strip()
                        new_active = current_active if payload.is_active is None else bool(payload.is_active)
                        new_type = current_type if payload.type is None else str(payload.type)

                        name_changing = payload.name is not None and new_name != current_name
                        active_changing = payload.is_active is not None and new_active != current_active
                        type_changing = payload.type is not None and new_type != current_type

                        if not name_changing and not active_changing and not type_changing:
                            raise LedgerValidationError("at least one account field must be updated")

                        if type_changing:
                            self._assert_account_type_change_allowed(cur, account_id)

                        if active_changing and not new_active:
                            self._assert_account_deactivation_allowed(
                                cur,
                                account_id,
                                current_name,
                            )

                        updates: list[str] = []
                        params: list[object] = []
                        if name_changing:
                            updates.append("name = %s")
                            params.append(new_name)
                        if active_changing:
                            updates.append("is_active = %s")
                            params.append(new_active)
                        if type_changing:
                            updates.append("type = %s")
                            params.append(new_type)
                        params.append(account_id)

                        cur.execute(
                            f"""
                            UPDATE accounts
                            SET {", ".join(updates)}, updated_at = NOW()
                            WHERE id = %s
                            RETURNING id, name, type, is_active, {audit_columns_sql()}
                            """,
                            params,
                        )
                        row = cur.fetchone()
                        assert row is not None
            except errors.UniqueViolation as exc:
                raise LedgerConflictError("account name already exists") from exc

        return AccountOut.model_validate(row)

    _ACCRUAL_PLAN_SELECT = """
        SELECT ap.id, ap.name, ap.direction, ap.party_id, ap.target_account_id,
               ap.frequency, ap.start_date, ap.end_date, ap.amount, ap.summary_template,
               ap.description_template, ap.day_of_week, ap.day_of_month, ap.month_of_year,
               ap.business_day_adjust, ap.created_by, ap.created_via, ap.created_at, ap.updated_by, ap.updated_via, ap.updated_at
        FROM accrual_plans ap
    """

    _ACCRUAL_PLAN_LIST_SELECT = """
        SELECT ap.id, ap.name, ap.direction, ap.party_id, ap.target_account_id,
               ap.frequency, ap.start_date, ap.end_date, ap.amount, ap.summary_template,
               ap.description_template, ap.day_of_week, ap.day_of_month, ap.month_of_year,
               ap.business_day_adjust, ap.created_by, ap.created_via, ap.created_at, ap.updated_by, ap.updated_via, ap.updated_at,
               EXISTS (
                   SELECT 1
                   FROM accrual_obligations ao
                   INNER JOIN settlement_allocations sa ON sa.obligation_id = ao.id
                   WHERE ao.accrual_plan_id = ap.id
               ) AS has_settlement_allocations
        FROM accrual_plans ap
    """

    _ACCRUAL_PLAN_SETTLEMENT_SQL: dict[AccrualPlanSettlementStatus, str | None] = {
        "any": None,
        "unsettled": """
            NOT EXISTS (
                SELECT 1
                FROM accrual_obligations ao
                INNER JOIN settlement_allocations sa ON sa.obligation_id = ao.id
                WHERE ao.accrual_plan_id = ap.id
            )
        """,
        "open": """
            EXISTS (
                SELECT 1
                FROM accrual_obligations ao
                WHERE ao.accrual_plan_id = ap.id
                  AND (
                    ao.status NOT IN ('settled', 'reconciled')
                    OR ao.open_amount > 0
                  )
            )
        """,
        "settled": """
            NOT EXISTS (
                SELECT 1
                FROM accrual_obligations ao
                WHERE ao.accrual_plan_id = ap.id
                  AND (
                    ao.status NOT IN ('settled', 'reconciled')
                    OR ao.open_amount > 0
                  )
            )
        """,
        "partially_settled": """
            EXISTS (
                SELECT 1
                FROM accrual_obligations ao
                INNER JOIN settlement_allocations sa ON sa.obligation_id = ao.id
                WHERE ao.accrual_plan_id = ap.id
            )
            AND EXISTS (
                SELECT 1
                FROM accrual_obligations ao
                WHERE ao.accrual_plan_id = ap.id
                  AND (
                    ao.status NOT IN ('settled', 'reconciled')
                    OR ao.open_amount > 0
                  )
            )
        """,
    }

    def list_accrual_plans(
        self,
        *,
        party_ids: list[int] | None = None,
        target_account_ids: list[int] | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
        name: str | None = None,
        settlement_status: AccrualPlanSettlementStatus | None = None,
        include_filter_options: bool = False,
    ) -> AccrualPlanListResponse:
        if settlement_status is None:
            settlement_status = "any"

        conditions: list[str] = []
        params: list[object] = []

        if party_ids:
            conditions.append("ap.party_id = ANY(%s)")
            params.append(list(party_ids))
        if target_account_ids:
            conditions.append("ap.target_account_id = ANY(%s)")
            params.append(list(target_account_ids))
        if from_date is not None:
            conditions.append("ap.end_date >= %s")
            params.append(from_date)
        if to_date is not None:
            conditions.append("ap.start_date <= %s")
            params.append(to_date)
        if name is not None:
            pattern = name.strip()
            if not pattern:
                raise LedgerValidationError("name pattern must be non-blank when provided")
            conditions.append("ap.name ~* %s")
            params.append(pattern)

        settlement_sql = self._ACCRUAL_PLAN_SETTLEMENT_SQL.get(settlement_status)
        if settlement_sql is None and settlement_status != "any":
            raise LedgerValidationError(
                "settlement_status must be one of "
                "'any', 'unsettled', 'open', 'partially_settled', 'settled'"
            )
        if settlement_sql:
            conditions.append(f"({settlement_sql.strip()})")

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                try:
                    cur.execute(
                        f"""
                        {self._ACCRUAL_PLAN_LIST_SELECT}
                        {where_clause}
                        ORDER BY ap.created_at DESC, ap.id DESC
                        """,
                        params,
                    )
                    rows = cur.fetchall()
                except errors.InvalidRegularExpression as exc:
                    raise LedgerValidationError("name is not a valid regular expression") from exc

                filter_options: AccrualPlanListFilterOptions | None = None
                if include_filter_options:
                    cur.execute(
                        """
                        SELECT
                          COALESCE(
                            ARRAY_AGG(DISTINCT party_id ORDER BY party_id)
                              FILTER (WHERE party_id IS NOT NULL),
                            ARRAY[]::BIGINT[]
                          ) AS party_ids,
                          COALESCE(
                            ARRAY_AGG(DISTINCT target_account_id ORDER BY target_account_id)
                              FILTER (WHERE target_account_id IS NOT NULL),
                            ARRAY[]::BIGINT[]
                          ) AS target_account_ids
                        FROM accrual_plans
                        """
                    )
                    opt_row = cur.fetchone()
                    assert opt_row is not None
                    filter_options = AccrualPlanListFilterOptions(
                        party_ids=[int(x) for x in opt_row["party_ids"]],
                        target_account_ids=[int(x) for x in opt_row["target_account_ids"]],
                    )

        return AccrualPlanListResponse(
            plans=[AccrualPlanOut.model_validate(row) for row in rows],
            filter_options=filter_options,
        )

    def get_accrual_plan_detail(self, plan_id: int) -> AccrualPlanDetailResponse:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    f"""
                    {self._ACCRUAL_PLAN_SELECT}
                    WHERE ap.id = %s
                    """,
                    (plan_id,),
                )
                plan_row = cur.fetchone()
                if not plan_row:
                    raise LedgerNotFoundError(f"accrual plan {plan_id} not found")

                cur.execute(
                    """
                    SELECT ao.id, ao.party_id, ao.accrual_plan_id, ao.source_entry_id,
                           je.entry_date AS source_entry_date,
                           je.summary AS source_entry_summary,
                           ao.source_line_id, ao.obligation_type, ao.status,
                           ao.original_amount, ao.open_amount, ao.due_date,
                           ao.created_by, ao.created_via, ao.created_at, ao.updated_by, ao.updated_via, ao.updated_at
                    FROM accrual_obligations ao
                    LEFT JOIN journal_entries je ON je.id = ao.source_entry_id
                    WHERE ao.accrual_plan_id = %s
                    ORDER BY je.entry_date ASC NULLS LAST, ao.id ASC
                    """,
                    (plan_id,),
                )
                obligation_rows = cur.fetchall()

                cur.execute(
                    """
                    SELECT
                      COALESCE(SUM(ao.original_amount), 0) AS total_original_accrued,
                      COALESCE(SUM(ao.original_amount - ao.open_amount), 0) AS total_settled_to_date,
                      COALESCE(
                        SUM(ao.open_amount) FILTER (
                          WHERE je.entry_date < CURRENT_DATE
                        ),
                        0
                      ) AS past_due,
                      COALESCE(
                        SUM(ao.open_amount) FILTER (
                          WHERE je.entry_date > CURRENT_DATE
                        ),
                        0
                      ) AS not_yet_due,
                      COALESCE(
                        SUM(ao.original_amount - ao.open_amount) FILTER (
                          WHERE je.entry_date > CURRENT_DATE
                        ),
                        0
                      ) AS unearned,
                      COALESCE(
                        SUM(ao.original_amount - ao.open_amount) FILTER (
                          WHERE je.entry_date > CURRENT_DATE
                        ),
                        0
                      ) AS prepaid
                    FROM accrual_obligations ao
                    LEFT JOIN journal_entries je ON je.id = ao.source_entry_id
                    WHERE ao.accrual_plan_id = %s
                    """,
                    (plan_id,),
                )
                summary_row = cur.fetchone()
                assert summary_row is not None

        return AccrualPlanDetailResponse(
            plan=AccrualPlanOut.model_validate(plan_row),
            obligations=[AccrualObligationOut.model_validate(row) for row in obligation_rows],
            summary=AccrualPlanSummaryRollups.model_validate(summary_row),
        )

    def preview_accrual_plan(
        self, payload: AccrualPlanCreate
    ) -> list[AccrualPreviewItem]:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                bridge_id = self._resolve_accrual_plan_bridge(cur, payload.direction)
                self._assert_accrual_plan_write_valid(cur, payload, bridge_id)
        dates = self._build_frequency_dates(payload)
        return [self._preview_item_from_payload(payload, dt, bridge_id) for dt in dates]

    def create_accrual_plan(self, payload: AccrualPlanCreate) -> AccrualPlanOut:
        preview = self.preview_accrual_plan(payload)
        if not preview:
            raise LedgerValidationError(
                f'accrual plan "{payload.name.strip()}": frequency {payload.frequency} '
                f"produced no entries between {payload.start_date} and {payload.end_date}"
            )

        try:
            with self._connection_factory() as conn:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        bridge_id = self._resolve_accrual_plan_bridge(cur, payload.direction)
                        self._assert_accrual_plan_write_valid(cur, payload, bridge_id)
                        cur.execute(
                            f"""
                            INSERT INTO accrual_plans (
                                name, direction, party_id, target_account_id,
                                frequency, start_date, end_date, amount, summary_template, description_template,
                                day_of_week, day_of_month, month_of_year, business_day_adjust
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            RETURNING id, name, direction, party_id, target_account_id,
                                      frequency, start_date, end_date, amount, summary_template, description_template,
                                      day_of_week, day_of_month, month_of_year, business_day_adjust,
                                      {audit_columns_sql()}
                            """,
                            self._accrual_plan_row_params(payload),
                        )
                        plan_row = cur.fetchone()
                        self._insert_accrual_plan_schedule(
                            cur, plan_row["id"], payload, preview, bridge_id
                        )
                        self._post_loan_interest(conn, self._accrual_plan_line_days(cur, plan_row["id"]))
        except (errors.RaiseException, errors.ForeignKeyViolation) as exc:
            _reraise_ledger_journal_db_error(exc)
        return AccrualPlanOut.model_validate(plan_row)

    def update_accrual_plan(self, plan_id: int, payload: AccrualPlanCreate) -> AccrualPlanOut:
        """Replace unsettled plan schedule from preview payload (#171)."""
        preview = self.preview_accrual_plan(payload)
        if not preview:
            raise LedgerValidationError(
                f'accrual plan "{payload.name.strip()}" (id={plan_id}): frequency {payload.frequency} '
                f"produced no entries between {payload.start_date} and {payload.end_date}"
            )

        try:
            with self._connection_factory() as conn:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        cur.execute(
                            "SELECT id, name FROM accrual_plans WHERE id = %s FOR UPDATE",
                            (plan_id,),
                        )
                        existing = cur.fetchone()
                        if not existing:
                            raise LedgerNotFoundError(f"accrual plan {plan_id} not found")
                        existing_name = existing["name"]

                        self._assert_accrual_plan_has_no_settlement_allocations(
                            cur, plan_id, existing_name
                        )
                        try:
                            bridge_id = self._resolve_accrual_plan_bridge(cur, payload.direction)
                            self._assert_accrual_plan_write_valid(cur, payload, bridge_id)
                        except LedgerValidationError as exc:
                            raise LedgerValidationError(
                                f'accrual plan "{existing_name}" (id={plan_id}): {exc}'
                            ) from exc

                        touched = self._accrual_plan_line_days(cur, plan_id)
                        cur.execute(
                            "DELETE FROM accrual_obligations WHERE accrual_plan_id = %s",
                            (plan_id,),
                        )
                        cur.execute(
                            "DELETE FROM journal_entries WHERE accrual_plan_id = %s",
                            (plan_id,),
                        )
                        cur.execute(
                            f"""
                            UPDATE accrual_plans
                            SET name = %s, direction = %s, party_id = %s, target_account_id = %s,
                                frequency = %s, start_date = %s, end_date = %s,
                                amount = %s, summary_template = %s, description_template = %s,
                                day_of_week = %s, day_of_month = %s, month_of_year = %s,
                                business_day_adjust = %s, updated_at = NOW()
                            WHERE id = %s
                            RETURNING id, name, direction, party_id, target_account_id,
                                      frequency, start_date, end_date, amount, summary_template, description_template,
                                      day_of_week, day_of_month, month_of_year, business_day_adjust,
                                      {audit_columns_sql()}
                            """,
                            (*self._accrual_plan_row_params(payload), plan_id),
                        )
                        plan_row = cur.fetchone()
                        self._insert_accrual_plan_schedule(
                            cur, plan_id, payload, preview, bridge_id
                        )
                        self._post_loan_interest(conn, touched + self._accrual_plan_line_days(cur, plan_id))
        except (errors.RaiseException, errors.ForeignKeyViolation) as exc:
            _reraise_ledger_journal_db_error(exc)
        return AccrualPlanOut.model_validate(plan_row)

    def cancel_accrual_plan(self, plan_id: int) -> None:
        """Remove an unsettled plan and its accrual journal entries and obligations (#170)."""
        with self._connection_factory() as conn:
            with conn.transaction():
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute(
                        "SELECT id, name FROM accrual_plans WHERE id = %s FOR UPDATE",
                        (plan_id,),
                    )
                    plan_row = cur.fetchone()
                    if not plan_row:
                        raise LedgerNotFoundError(f"accrual plan {plan_id} not found")
                    plan_name = plan_row["name"]

                    cur.execute(
                        """
                        SELECT 1
                        FROM accrual_obligations ao
                        INNER JOIN settlement_allocations sa ON sa.obligation_id = ao.id
                        WHERE ao.accrual_plan_id = %s
                        LIMIT 1
                        """,
                        (plan_id,),
                    )
                    if cur.fetchone():
                        raise LedgerConflictError(
                            f'accrual plan "{plan_name}" has settlement allocations and cannot be cancelled'
                        )

                    touched = self._accrual_plan_line_days(cur, plan_id)
                    cur.execute(
                        "DELETE FROM accrual_obligations WHERE accrual_plan_id = %s",
                        (plan_id,),
                    )
                    cur.execute(
                        "DELETE FROM journal_entries WHERE accrual_plan_id = %s",
                        (plan_id,),
                    )
                    cur.execute("DELETE FROM accrual_plans WHERE id = %s", (plan_id,))
                    self._post_loan_interest(conn, touched)

    def get_ledger_settings(self) -> LedgerSettingsOut:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    f"""
                    SELECT accounts_receivable_account_id, accounts_payable_account_id,
                           unearned_revenue_account_id, prepaid_expenses_account_id,
                           unallocated_debits_account_id, unallocated_credits_account_id,
                           default_cheque_credit_account_id, default_cheque_debit_account_id,
                           default_cash_account_id,
                           max_attachment_upload_bytes, max_cheque_series_count,
                           scanner_device_uri, max_scanned_pages, scan_dpi, scan_color_mode,
                           pdf_page_size, {audit_columns_sql()}
                    FROM ledger_settings
                    WHERE id = 1
                    """
                )
                row = cur.fetchone()
                if not row:
                    raise LedgerValidationError("ledger settings row is missing")
        return LedgerSettingsOut.model_validate(row)

    def update_ledger_settings(self, payload: LedgerSettingsUpdate) -> LedgerSettingsOut:
        fields_set = payload.model_fields_set
        cash_default_update = "default_cash_account_id" in fields_set
        with self._connection_factory() as conn:
            with conn.transaction():
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute(
                        """
                        SELECT accounts_receivable_account_id, accounts_payable_account_id,
                               unearned_revenue_account_id, prepaid_expenses_account_id,
                               unallocated_debits_account_id, unallocated_credits_account_id,
                               default_cheque_credit_account_id, default_cheque_debit_account_id,
                               default_cash_account_id
                        FROM ledger_settings
                        WHERE id = 1
                        FOR UPDATE
                        """
                    )
                    existing = cur.fetchone()
                    if not existing:
                        raise LedgerValidationError("ledger settings row is missing")

                    self._validate_ledger_settings_accounts(cur, payload, existing)
                    cur.execute(
                        f"""
                        UPDATE ledger_settings
                        SET accounts_receivable_account_id = COALESCE(%s, accounts_receivable_account_id),
                            accounts_payable_account_id = COALESCE(%s, accounts_payable_account_id),
                            unearned_revenue_account_id = COALESCE(%s, unearned_revenue_account_id),
                            prepaid_expenses_account_id = COALESCE(%s, prepaid_expenses_account_id),
                            unallocated_debits_account_id = COALESCE(
                                %s, unallocated_debits_account_id
                            ),
                            unallocated_credits_account_id = COALESCE(
                                %s, unallocated_credits_account_id
                            ),
                            default_cheque_credit_account_id = COALESCE(
                                %s, default_cheque_credit_account_id
                            ),
                            default_cheque_debit_account_id = COALESCE(
                                %s, default_cheque_debit_account_id
                            ),
                            default_cash_account_id = CASE
                                WHEN %s THEN %s ELSE default_cash_account_id
                            END,
                            max_attachment_upload_bytes = COALESCE(
                                %s, max_attachment_upload_bytes
                            ),
                            scanner_device_uri = COALESCE(%s, scanner_device_uri),
                            max_scanned_pages = COALESCE(%s, max_scanned_pages),
                            scan_dpi = COALESCE(%s, scan_dpi),
                            scan_color_mode = COALESCE(%s, scan_color_mode),
                            pdf_page_size = COALESCE(%s, pdf_page_size),
                            updated_at = NOW()
                        WHERE id = 1
                        RETURNING accounts_receivable_account_id, accounts_payable_account_id,
                                  unearned_revenue_account_id, prepaid_expenses_account_id,
                                  unallocated_debits_account_id, unallocated_credits_account_id,
                                  default_cheque_credit_account_id,
                                  default_cheque_debit_account_id,
                                  default_cash_account_id,
                                  max_attachment_upload_bytes,
                                  max_cheque_series_count,
                                  scanner_device_uri, max_scanned_pages, scan_dpi, scan_color_mode,
                                  pdf_page_size, {audit_columns_sql()}
                        """,
                        (
                            payload.accounts_receivable_account_id,
                            payload.accounts_payable_account_id,
                            payload.unearned_revenue_account_id,
                            payload.prepaid_expenses_account_id,
                            payload.unallocated_debits_account_id,
                            payload.unallocated_credits_account_id,
                            payload.default_cheque_credit_account_id,
                            payload.default_cheque_debit_account_id,
                            cash_default_update,
                            payload.default_cash_account_id,
                            payload.max_attachment_upload_bytes,
                            payload.scanner_device_uri,
                            payload.max_scanned_pages,
                            payload.scan_dpi,
                            payload.scan_color_mode,
                            payload.pdf_page_size,
                        ),
                    )
                    row = cur.fetchone()
        return LedgerSettingsOut.model_validate(row)

    def list_open_obligations(self, party_id: int) -> list[AccrualObligationOut]:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT ao.id, ao.party_id, ao.accrual_plan_id, ao.source_entry_id,
                           je.entry_date AS source_entry_date,
                           je.summary AS source_entry_summary,
                           ao.source_line_id, ao.obligation_type, ao.status,
                           ao.original_amount, ao.open_amount, ao.due_date,
                           ao.created_by, ao.created_via, ao.created_at, ao.updated_by, ao.updated_via, ao.updated_at
                    FROM accrual_obligations ao
                    LEFT JOIN journal_entries je ON je.id = ao.source_entry_id
                    WHERE ao.party_id = %s
                      AND ao.status IN ('open', 'partially_settled')
                    ORDER BY ao.created_at ASC, ao.id ASC
                    """,
                    (party_id,),
                )
                rows = cur.fetchall()
        return [AccrualObligationOut.model_validate(row) for row in rows]

    @staticmethod
    def _list_obligations_for_import_settlement_cur(
        cur,
        *,
        party_id: int,
        target_account_id: int,
        obligation_type: Literal["receivable", "payable"],
    ) -> list[AccrualObligationOut]:
        cur.execute(
            """
            SELECT ao.id, ao.party_id, ao.accrual_plan_id, ao.source_entry_id,
                   je.entry_date AS source_entry_date,
                   je.summary AS source_entry_summary,
                   ao.source_line_id, ao.obligation_type, ao.status,
                   ao.original_amount, ao.open_amount, ao.due_date,
                   ao.created_by, ao.created_via, ao.created_at, ao.updated_by, ao.updated_via, ao.updated_at
            FROM accrual_obligations ao
            INNER JOIN accrual_plans ap ON ap.id = ao.accrual_plan_id
            LEFT JOIN journal_entries je ON je.id = ao.source_entry_id
            WHERE ao.party_id = %s
              AND ao.obligation_type = %s
              AND ap.target_account_id = %s
              AND ao.status IN ('open', 'partially_settled')
            ORDER BY je.entry_date ASC NULLS LAST, ao.id ASC
            """,
            (party_id, obligation_type, target_account_id),
        )
        return [AccrualObligationOut.model_validate(row) for row in cur.fetchall()]

    def list_obligations_for_import_settlement(
        self,
        *,
        party_id: int,
        target_account_id: int,
        obligation_type: Literal["receivable", "payable"],
    ) -> list[AccrualObligationOut]:
        """Open obligations for CSV auto-settlement: party, plan target account, FIFO (#152)."""
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                return self._list_obligations_for_import_settlement_cur(
                    cur,
                    party_id=party_id,
                    target_account_id=target_account_id,
                    obligation_type=obligation_type,
                )

    def update_obligation_status(
        self, obligation_id: int, payload: ObligationStatusUpdate
    ) -> AccrualObligationOut:
        with self._connection_factory() as conn:
            with conn.transaction():
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute(
                        "SELECT status FROM accrual_obligations WHERE id = %s",
                        (obligation_id,),
                    )
                    current = cur.fetchone()
                    if not current:
                        raise LedgerNotFoundError(f"obligation {obligation_id} not found")
                    if current["status"] in {"settled", "reconciled"} and not payload.force_override:
                        raise LedgerValidationError(
                            "obligation already settled/reconciled; pass force_override=true to change status"
                        )
                    cur.execute(
                        f"""
                        UPDATE accrual_obligations
                        SET status = %s, updated_at = NOW()
                        WHERE id = %s
                        RETURNING id, party_id, accrual_plan_id, source_entry_id, source_line_id,
                                  obligation_type, status, original_amount, open_amount, due_date,
                                  {audit_columns_sql()}
                        """,
                        (payload.status, obligation_id),
                    )
                    row = cur.fetchone()
        return AccrualObligationOut.model_validate(row)

    def record_settlement(self, payload: SettlementWrite) -> SettlementOut:
        allocated_total = sum((item.amount for item in payload.allocations), Decimal("0"))
        if allocated_total > payload.amount:
            raise LedgerValidationError("allocated amount cannot exceed settlement amount")

        try:
            with self._connection_factory() as conn:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        settings = self._fetch_settings_row(cur)
                        if payload.settlement_type == "receipt":
                            if settings["accounts_receivable_account_id"] is None:
                                raise LedgerValidationError("configure accounts receivable account in ledger settings first")
                        else:
                            if settings["accounts_payable_account_id"] is None:
                                raise LedgerValidationError("configure accounts payable account in ledger settings first")

                        self._assert_account_active(cur, payload.cash_account_id)
                        obligations = self._load_settlement_obligations(
                            cur, payload.party_id, payload.allocations
                        )
                        self._validate_obligation_types_for_settlement(
                            payload.settlement_type, obligations
                        )
                        self._validate_allocation_amounts(payload.allocations, obligations)
                        allocation_by_id = {
                            item.obligation_id: item.amount for item in payload.allocations
                        }
                        due_allocated = Decimal("0")
                        early_allocated = Decimal("0")
                        if payload.settlement_type == "receipt":
                            due_allocated, early_allocated = self._split_receipt_allocations(
                                payload.event_date,
                                obligations,
                                allocation_by_id,
                            )
                            if (
                                early_allocated > 0 or payload.amount > allocated_total
                            ) and settings["unearned_revenue_account_id"] is None:
                                raise LedgerValidationError(
                                    "configure unearned revenue account for early/over receipts"
                                )
                        else:
                            due_allocated, early_allocated = self._split_payment_allocations(
                                payload.event_date,
                                obligations,
                                allocation_by_id,
                            )
                            if (
                                early_allocated > 0 or payload.amount > allocated_total
                            ) and settings["prepaid_expenses_account_id"] is None:
                                raise LedgerValidationError(
                                    "configure prepaid expenses account for early/over payments"
                                )

                        collapse_same_day = self._allocations_all_same_accrual_day(
                            obligations, allocation_by_id, payload.event_date
                        )

                        touched_entry_ids: set[int] = set()
                        obligation_line_ids: dict[int, int] | None = None
                        if collapse_same_day:
                            primary_entry_id: int | None = None
                            if payload.settlement_type == "receipt":
                                bridge_id = settings["accounts_receivable_account_id"]
                                settle_fn = self._same_day_settle_receivable_obligation
                            else:
                                bridge_id = settings["accounts_payable_account_id"]
                                settle_fn = self._same_day_settle_payable_obligation
                            for obligation in obligations:
                                alloc_amt = allocation_by_id[obligation["id"]]
                                if alloc_amt <= Decimal("0"):
                                    continue
                                accrual_eid = obligation["source_entry_id"]
                                touched_entry_ids.add(accrual_eid)
                                if primary_entry_id is None:
                                    primary_entry_id = accrual_eid
                                settle_fn(
                                    cur,
                                    obligation,
                                    alloc_amt,
                                    payload.cash_account_id,
                                    bridge_id,
                                )
                            assert primary_entry_id is not None
                            unapplied = payload.amount - allocated_total
                            if unapplied > Decimal("0"):
                                if payload.settlement_type == "receipt":
                                    role_id = settings["unearned_revenue_account_id"]
                                    self._assert_account_active(cur, role_id)
                                    self._append_cash_and_unearned_lines(
                                        cur,
                                        primary_entry_id,
                                        payload.party_id,
                                        payload.cash_account_id,
                                        role_id,
                                        unapplied,
                                    )
                                else:
                                    role_id = settings["prepaid_expenses_account_id"]
                                    self._assert_account_active(cur, role_id)
                                    self._append_cash_and_prepaid_lines(
                                        cur,
                                        primary_entry_id,
                                        payload.party_id,
                                        payload.cash_account_id,
                                        role_id,
                                        unapplied,
                                    )
                            for eid in touched_entry_ids:
                                cur.execute(
                                    "UPDATE journal_entries SET updated_at = NOW() WHERE id = %s",
                                    (eid,),
                                )
                            entry_id = primary_entry_id
                        else:
                            settlement_summary = self._settlement_journal_summary(
                                obligations, allocation_by_id
                            )

                            cur.execute(
                                """
                                INSERT INTO journal_entries (entry_date, summary, description)
                                VALUES (%s, %s, %s)
                                RETURNING id
                                """,
                                (
                                    payload.event_date,
                                    settlement_summary,
                                    payload.note,
                                ),
                            )
                            entry_id = cur.fetchone()["id"]
                            obligation_line_ids = self._insert_settlement_journal_lines(
                                cur,
                                payload,
                                settings,
                                entry_id,
                                allocated_total,
                                obligations,
                                allocation_by_id,
                                due_allocated=due_allocated,
                                early_allocated=early_allocated,
                            )
                            touched_entry_ids = {entry_id}

                        allocation_ids = self._insert_settlement_allocations_and_update_obligations(
                            cur,
                            entry_id,
                            obligations,
                            allocation_by_id,
                            obligation_line_ids=obligation_line_ids,
                            collapse_same_day=collapse_same_day,
                            cash_account_id=payload.cash_account_id,
                        )
                        self._relink_accrual_attachments_to_settlement_entry(
                            cur,
                            entry_id,
                            obligations,
                            allocation_by_id,
                        )
                        self._apply_early_settlement_reclassifications(
                            cur,
                            settlement_type=payload.settlement_type,
                            collapse_same_day=collapse_same_day,
                            event_date=payload.event_date,
                            obligations=obligations,
                            allocation_by_id=allocation_by_id,
                            settings=settings,
                        )
                        for eid in touched_entry_ids:
                            self._assert_entry_balanced(cur, eid)
                        # The settlement's entry, plus accrual entries it appended to or reclassified.
                        self._post_loan_interest(conn, self._entry_line_days(
                            cur, touched_entry_ids | {o["source_entry_id"] for o in obligations if o["source_entry_id"]},
                        ))
        except (errors.RaiseException, errors.ForeignKeyViolation) as exc:
            _reraise_ledger_journal_db_error(exc)
        return SettlementOut(
            entry_id=entry_id,
            allocation_ids=allocation_ids,
            allocated_amount=allocated_total,
            unapplied_amount=payload.amount - allocated_total,
        )

    def validate_import_entry_settlements(self, payload: JournalEntryWrite) -> None:
        """Validate journal lines with ``obligation_id`` before batch posting (#151)."""
        self.validate_journal_entry_settlements(payload)

    def validate_journal_entry_settlements(self, payload: JournalEntryWrite) -> None:
        """Validate journal lines with ``obligation_id`` (import or manual create)."""
        if not self._settlement_lines_from_payload(payload):
            return
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                settings = self._fetch_settings_row(cur)
                self._validate_journal_entry_settlement_lines(cur, payload, settings)

    def list_entries(
        self,
        *,
        from_date=None,
        to_date=None,
        needs_review: bool | None = None,
        account_ids: list[int] | None = None,
        party_ids: list[int] | None = None,
        accrual_plan_ids: list[int] | None = None,
        amount_low: int | None = None,
        amount_high: int | None = None,
        cheque_association: str = "any",
        import_batch_id: int | None = None,
        import_basename: str | None = None,
        limit: int = 50,
        offset: int = 0,
        sort_tokens: list[str] | None = None,
    ) -> list[JournalEntryListItem]:
        if import_batch_id is not None and import_basename is not None:
            raise LedgerValidationError(
                "import_batch_id and import_basename cannot both be set for journal list"
            )
        if import_basename is not None:
            stripped = import_basename.strip()
            if not stripped:
                raise LedgerValidationError("import_basename must be non-blank when provided")
            import_basename = stripped
        if cheque_association not in ("any", "with_cheque", "without_cheque"):
            raise LedgerValidationError(
                "cheque_association must be one of 'any', 'with_cheque', 'without_cheque'"
            )
        if amount_low is not None and amount_low < 0:
            raise LedgerValidationError("amount_low must be a non-negative integer")
        if amount_high is not None and amount_high < 0:
            raise LedgerValidationError("amount_high must be a non-negative integer")
        if (
            amount_low is not None
            and amount_high is not None
            and amount_low > amount_high
        ):
            raise LedgerValidationError(
                "amount_low must be less than or equal to amount_high"
            )

        conditions: list[str] = []
        params: list[object] = []
        if from_date is not None:
            conditions.append("je.entry_date >= %s")
            params.append(from_date)
        if to_date is not None:
            conditions.append("je.entry_date <= %s")
            params.append(to_date)
        if needs_review is True:
            conditions.append("je.requires_review IS TRUE")
        if account_ids:
            conditions.append(
                "EXISTS (SELECT 1 FROM journal_lines jl_a "
                "WHERE jl_a.entry_id = je.id AND jl_a.account_id = ANY(%s))"
            )
            params.append(list(account_ids))
        if party_ids:
            conditions.append(
                "EXISTS (SELECT 1 FROM journal_lines jl_p "
                "WHERE jl_p.entry_id = je.id AND jl_p.party_id = ANY(%s))"
            )
            params.append(list(party_ids))
        if accrual_plan_ids:
            plan_ids = list(accrual_plan_ids)
            conditions.append(
                "(je.accrual_plan_id = ANY(%s) OR EXISTS ("
                "SELECT 1 FROM settlement_allocations sa "
                "INNER JOIN accrual_obligations ao ON ao.id = sa.obligation_id "
                "WHERE sa.entry_id = je.id AND ao.accrual_plan_id = ANY(%s)))"
            )
            params.extend([plan_ids, plan_ids])
        if cheque_association == "with_cheque":
            conditions.append("je.cheque_id IS NOT NULL")
        elif cheque_association == "without_cheque":
            conditions.append("je.cheque_id IS NULL")
        if import_batch_id is not None:
            conditions.append("je.import_batch_id = %s")
            params.append(import_batch_id)
        elif import_basename is not None:
            conditions.append(
                "EXISTS (SELECT 1 FROM import_batches ib "
                "WHERE ib.id = je.import_batch_id "
                "AND LOWER(ib.basename) = LOWER(%s))"
            )
            params.append(import_basename)
        if amount_low is not None or amount_high is not None:
            if amount_low is not None:
                conditions.append(f"{JOURNAL_ENTRY_LIST_AMOUNT_EXPR} >= %s")
                params.append(Decimal(amount_low))
            if amount_high is not None:
                conditions.append(f"{JOURNAL_ENTRY_LIST_AMOUNT_EXPR} <= %s")
                params.append(Decimal(amount_high))

        and_clause = f"AND {' AND '.join(conditions)}" if conditions else ""
        order_by = self._journal_entry_list_order_by(sort_tokens)
        list_params = [*params, limit, offset]
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    f"""
                    SELECT je.id, je.entry_date, je.summary, je.description, je.requires_review,
                           je.cheque_id, je.created_by, je.created_via, je.created_at, je.updated_by, je.updated_via, je.updated_at
                    FROM journal_entries je
                    WHERE EXISTS (SELECT 1 FROM journal_lines jl WHERE jl.entry_id = je.id)
                    {and_clause}
                    {order_by}
                    LIMIT %s OFFSET %s
                    """,
                    list_params,
                )
                headers = cur.fetchall()

                if not headers:
                    return []

                entry_ids = [row["id"] for row in headers]
                cur.execute(
                    """
                    SELECT jl.entry_id, jl.amount, a.name AS account_name, p.name AS party_name
                    FROM journal_lines jl
                    JOIN accounts a ON a.id = jl.account_id
                    LEFT JOIN parties p ON p.id = jl.party_id
                    WHERE jl.entry_id = ANY(%s)
                    ORDER BY jl.entry_id ASC, jl.id ASC
                    """,
                    (entry_ids,),
                )
                line_rows = cur.fetchall()

        lines_by_entry: dict[int, list[tuple[Decimal, str]]] = defaultdict(list)
        parties_by_entry: dict[int, list[str]] = defaultdict(list)
        for row in line_rows:
            lines_by_entry[row["entry_id"]].append(
                (Decimal(row["amount"]), row["account_name"]),
            )
            party_name = row["party_name"]
            if party_name and party_name not in parties_by_entry[row["entry_id"]]:
                parties_by_entry[row["entry_id"]].append(party_name)

        out: list[JournalEntryListItem] = []
        for header in headers:
            entry_id = header["id"]
            lines = lines_by_entry.get(entry_id, [])
            debit_label, credit_label, amount = labels_and_amount_for_journal_list_lines(lines)
            party_labels = ", ".join(parties_by_entry.get(entry_id, [])) or "—"
            out.append(
                JournalEntryListItem(
                    id=entry_id,
                    entry_date=header["entry_date"],
                    summary=header["summary"],
                    description=header["description"],
                    requires_review=bool(header.get("requires_review")),
                    cheque_id=header.get("cheque_id"),
                    **{c: header[c] for c in AUDIT_COLUMNS},
                    debit_side_label=debit_label,
                    credit_side_label=credit_label,
                    party_labels=party_labels,
                    amount=amount,
                )
            )
        return out

    def income_expense_report(
        self,
        *,
        start_date: date,
        end_date: date,
        exclude_zero_balance_accounts: bool,
        preset: str | None = None,
    ) -> IncomeExpenseReportOut:
        """Aggregate posted P&L lines for ``[start_date, end_date]`` inclusive on ``entry_date``."""
        if end_date < start_date:
            raise LedgerValidationError("end_date must be on or after start_date")

        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT a.id, a.name, a.type, a.is_active,
                           COALESCE(SUM(pl.amount), 0) AS raw_line_total
                    FROM accounts a
                    LEFT JOIN (
                        SELECT jl.account_id, jl.amount
                        FROM journal_lines jl
                        INNER JOIN journal_entries je ON je.id = jl.entry_id
                          AND je.entry_date >= %s AND je.entry_date <= %s
                    ) pl ON pl.account_id = a.id
                    WHERE a.type IN ('revenue', 'expense')
                    GROUP BY a.id, a.name, a.type, a.is_active
                    """,
                    (start_date, end_date),
                )
                raw_rows = cur.fetchall()

        rows_sorted = sorted(raw_rows, key=lambda r: str(r["name"]))

        revenue_all: list[IncomeExpenseAccountRowOut] = []
        expense_all: list[IncomeExpenseAccountRowOut] = []
        total_revenue = Decimal("0")
        total_expense = Decimal("0")

        for row in rows_sorted:
            acct_type = row["type"]
            raw_total = Decimal(row["raw_line_total"])
            natural = natural_pl_total_for_account_type(acct_type, raw_total)
            if not bool(row["is_active"]) and natural == Decimal("0"):
                continue
            out_row = IncomeExpenseAccountRowOut(
                account_id=row["id"],
                account_name=row["name"],
                account_type=acct_type,
                is_active=bool(row["is_active"]),
                amount=natural,
            )
            if acct_type == "revenue":
                revenue_all.append(out_row)
                total_revenue += natural
            else:
                expense_all.append(out_row)
                total_expense += natural

        if exclude_zero_balance_accounts:
            revenue_accounts = [r for r in revenue_all if r.amount != Decimal("0")]
            expense_accounts = [r for r in expense_all if r.amount != Decimal("0")]
        else:
            revenue_accounts = revenue_all
            expense_accounts = expense_all

        net_income = total_revenue - total_expense
        preset_out = (
            preset
            if preset in ("current_year_to_date", "prior_full_year", "prior_year_to_date")
            else None
        )

        return IncomeExpenseReportOut(
            period=IncomeExpensePeriodEcho(start_date=start_date, end_date=end_date),
            currency_label=INCOME_EXPENSE_CURRENCY_LABEL,
            preset=preset_out,
            exclude_zero_balance_accounts=exclude_zero_balance_accounts,
            revenue_accounts=revenue_accounts,
            expense_accounts=expense_accounts,
            total_revenue=total_revenue,
            total_expense=total_expense,
            net_income=net_income,
        )

    def balance_sheet_report(
        self,
        *,
        as_of_date: date,
        exclude_requires_review: bool,
        preset: str | None = None,
    ) -> BalanceSheetReportOut:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                review_filter = ""
                params: list[object] = [as_of_date]
                if exclude_requires_review:
                    review_filter = "AND je.requires_review IS NOT TRUE"

                cur.execute(
                    f"""
                    SELECT a.id, a.name, a.type, a.is_active, COALESCE(SUM(jl.amount), 0) AS raw_line_total
                    FROM accounts a
                    LEFT JOIN (
                        SELECT jl.account_id, jl.amount
                        FROM journal_lines jl
                        INNER JOIN journal_entries je ON je.id = jl.entry_id
                          AND je.entry_date <= %s
                          {review_filter}
                    ) jl ON jl.account_id = a.id
                    WHERE a.type IN ('asset', 'liability', 'equity')
                    GROUP BY a.id, a.name, a.type, a.is_active
                    """,
                    params,
                )
                raw_bs_rows = cur.fetchall()

                cur.execute(
                    f"""
                    SELECT a.type, COALESCE(SUM(pl.amount), 0) AS raw_line_total
                    FROM accounts a
                    LEFT JOIN (
                        SELECT jl.account_id, jl.amount
                        FROM journal_lines jl
                        INNER JOIN journal_entries je ON je.id = jl.entry_id
                          AND je.entry_date <= %s
                          {review_filter}
                    ) pl ON pl.account_id = a.id
                    WHERE a.type IN ('revenue', 'expense')
                    GROUP BY a.type
                    """,
                    params,
                )
                raw_pl_rows = cur.fetchall()

        rows_sorted = sorted(raw_bs_rows, key=lambda r: str(r["name"]))
        assets_accounts: list[BalanceSheetAccountRowOut] = []
        liabilities_accounts: list[BalanceSheetAccountRowOut] = []
        equity_accounts: list[BalanceSheetAccountRowOut] = []
        assets_total = Decimal("0")
        liabilities_total = Decimal("0")
        equity_ledger_total = Decimal("0")

        for row in rows_sorted:
            acct_type = str(row["type"])
            natural = natural_balance_sheet_total_for_account_type(
                acct_type,
                Decimal(row["raw_line_total"]),
            )
            if not bool(row["is_active"]) and natural == Decimal("0"):
                continue
            out_row = BalanceSheetAccountRowOut(
                account_id=int(row["id"]),
                account_name=str(row["name"]),
                account_type=acct_type,  # type: ignore[arg-type]
                is_active=bool(row["is_active"]),
                is_computed=False,
                amount=natural,
            )
            if acct_type == "asset":
                assets_accounts.append(out_row)
                assets_total += natural
            elif acct_type == "liability":
                liabilities_accounts.append(out_row)
                liabilities_total += natural
            else:
                equity_accounts.append(out_row)
                equity_ledger_total += natural

        pl_by_type: dict[str, Decimal] = {"revenue": Decimal("0"), "expense": Decimal("0")}
        for row in raw_pl_rows:
            acct_type = str(row["type"])
            pl_by_type[acct_type] = natural_pl_total_for_account_type(
                acct_type,
                Decimal(row["raw_line_total"]),
            )
        retained_earnings = pl_by_type["revenue"] - pl_by_type["expense"]
        equity_accounts.append(
            BalanceSheetAccountRowOut(
                account_id=None,
                account_name="Retained Earnings",
                account_type="computed_equity",
                is_active=None,
                is_computed=True,
                amount=retained_earnings,
            )
        )
        equity_total = equity_ledger_total + retained_earnings
        liabilities_plus_equity = liabilities_total + equity_total
        difference = assets_total - liabilities_plus_equity

        preset_out = preset if preset in ("today", "prior_year_end") else None
        return BalanceSheetReportOut(
            period=BalanceSheetPeriodEcho(as_of_date=as_of_date),
            currency_label=BALANCE_SHEET_CURRENCY_LABEL,
            preset=preset_out,
            exclude_requires_review=exclude_requires_review,
            assets=BalanceSheetSectionOut(
                section="assets",
                label="Assets",
                accounts=assets_accounts,
                total=assets_total,
            ),
            liabilities=BalanceSheetSectionOut(
                section="liabilities",
                label="Liabilities",
                accounts=liabilities_accounts,
                total=liabilities_total,
            ),
            equity=BalanceSheetSectionOut(
                section="equity",
                label="Equity",
                accounts=equity_accounts,
                total=equity_total,
            ),
            balance_check=BalanceSheetBalanceCheckOut(
                assets_total=assets_total,
                liabilities_total=liabilities_total,
                equity_total=equity_total,
                liabilities_plus_equity=liabilities_plus_equity,
                is_balanced=difference == Decimal("0"),
                difference=difference,
            ),
        )

    def account_statement_report(
        self,
        *,
        account_id: int,
        start_date: date,
        end_date: date,
    ) -> AccountStatementReportOut:
        if end_date < start_date:
            raise LedgerValidationError("end_date must be on or after start_date")
        try:
            with self._connection_factory() as conn:
                with conn.cursor(row_factory=dict_row) as cur:
                    return build_account_statement_report(
                        cur,
                        account_id=account_id,
                        start_date=start_date,
                        end_date=end_date,
                    )
        except AccountStatementNotFoundError as exc:
            raise LedgerNotFoundError(str(exc)) from exc
        except AccountStatementValidationError as exc:
            raise LedgerValidationError(str(exc)) from exc

    def list_account_lines(
        self,
        account_id: int,
        *,
        from_date=None,
        to_date=None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AccountLedgerLineOut]:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    "SELECT 1 FROM accounts WHERE id = %s",
                    (account_id,),
                )
                if not cur.fetchone():
                    raise LedgerNotFoundError(f"account {account_id} not found")

                conditions = ["jl.account_id = %s"]
                params: list[object] = [account_id]
                if from_date is not None:
                    conditions.append("je.entry_date >= %s")
                    params.append(from_date)
                if to_date is not None:
                    conditions.append("je.entry_date <= %s")
                    params.append(to_date)
                params.extend([limit, offset])
                cur.execute(
                    f"""
                    SELECT
                        jl.id AS line_id,
                        je.id AS entry_id,
                        je.entry_date,
                        je.description,
                        jl.amount
                    FROM journal_lines jl
                    JOIN journal_entries je ON je.id = jl.entry_id
                    WHERE {' AND '.join(conditions)}
                    ORDER BY je.entry_date DESC, jl.id DESC
                    LIMIT %s OFFSET %s
                    """,
                    params,
                )
                rows = cur.fetchall()
        return [AccountLedgerLineOut.model_validate(row) for row in rows]

    @staticmethod
    def _reopen_cleared_cheque_if_unreferenced(cur, cheque_id: int | None) -> None:
        """When no journal entry references a cheque, cleared register rows return to open (#90)."""
        if cheque_id is None:
            return
        cur.execute(
            """
            UPDATE cheques
            SET status = 'open', cleared_date = NULL, updated_at = NOW()
            WHERE id = %s
              AND status = 'cleared'
              AND NOT EXISTS (SELECT 1 FROM journal_entries WHERE cheque_id = %s)
            """,
            (cheque_id, cheque_id),
        )

    @staticmethod
    def _assert_journal_cheque_reference(cur, cheque_id: int | None) -> None:
        if cheque_id is None:
            return
        cur.execute("SELECT 1 FROM cheques WHERE id = %s", (cheque_id,))
        if cur.fetchone() is None:
            raise LedgerValidationError("journal entry references unknown cheque")

    @staticmethod
    def _assert_journal_cheque_clearing_dates(
        cur,
        *,
        cheque_id: int | None,
        entry_date: date,
    ) -> None:
        """Reject manual journal saves that would clear a cheque before its issue date (#241)."""
        if cheque_id is None:
            return
        cur.execute(
            """
            SELECT c.issue_date, c.cheque_number, a.name AS credit_account_name
            FROM cheques c
            INNER JOIN accounts a ON a.id = c.credit_account_id
            WHERE c.id = %s
            """,
            (cheque_id,),
        )
        row = cur.fetchone()
        if row is None:
            return
        issue_date = row["issue_date"]
        if entry_date < issue_date:
            cheque_number = int(row["cheque_number"])
            credit_account_name = row["credit_account_name"]
            raise LedgerValidationError(
                f"Journal entry date {entry_date.isoformat()} is before cheque issue date "
                f"{issue_date.isoformat()} (cheque #{cheque_number}, account {credit_account_name!r}).",
            )

    @staticmethod
    def _sync_cheque_register_after_journal_save(
        cur,
        *,
        entry_date: date,
        new_cheque_id: int | None,
        prev_cheque_id: int | None,
    ) -> None:
        """Set register row to cleared when a journal entry links a cheque (#93); shared by all save paths."""
        if new_cheque_id is None:
            return
        cur.execute(
            "SELECT status FROM cheques WHERE id = %s FOR UPDATE",
            (new_cheque_id,),
        )
        row = cur.fetchone()
        if not row:
            return
        status = row["status"]
        if status == "void":
            raise LedgerValidationError("cannot link a void cheque to a journal entry")
        unchanged_link = prev_cheque_id is not None and prev_cheque_id == new_cheque_id
        if status == "cleared":
            if not unchanged_link:
                raise LedgerValidationError(
                    "cheque is already cleared; only the linked journal entry can reference it",
                )
            cur.execute(
                """
                UPDATE cheques
                SET cleared_date = %s, updated_at = NOW()
                WHERE id = %s
                """,
                (entry_date, new_cheque_id),
            )
            return
        if status != "open":
            raise LedgerValidationError("only open cheques can be linked for clearing")
        cur.execute(
            """
            UPDATE cheques
            SET status = 'cleared', cleared_date = %s, updated_at = NOW()
            WHERE id = %s
            """,
            (entry_date, new_cheque_id),
        )

    _CHEQUE_SORT_FIELDS: frozenset[str] = frozenset(
        {
            "status",
            "cheque_number",
            "summary",
            "issue_date",
            "cleared_date",
            "amount",
            "credit_account_id",
            "debit_account_id",
            "party_id",
            "id",
        }
    )

    _JOURNAL_ENTRY_SORT_SQL: dict[str, str] = {
        "entry_date": "je.entry_date",
        "summary": "je.summary",
        "requires_review": "je.requires_review",
        "party_labels": JOURNAL_ENTRY_PARTY_LABELS_EXPR,
        "debit_label": JOURNAL_ENTRY_DEBIT_LABEL_EXPR,
        "credit_label": JOURNAL_ENTRY_CREDIT_LABEL_EXPR,
        "amount": JOURNAL_ENTRY_LIST_AMOUNT_EXPR,
        "id": "je.id",
    }

    _JOURNAL_ENTRY_SORT_FIELDS: frozenset[str] = frozenset(_JOURNAL_ENTRY_SORT_SQL.keys())

    @classmethod
    def _journal_entry_list_order_by(cls, sort_tokens: list[str] | None) -> str:
        if not sort_tokens:
            return "ORDER BY je.entry_date DESC, je.id DESC"
        clauses: list[str] = []
        saw_id = False
        for token in sort_tokens:
            if ":" not in token:
                raise LedgerValidationError(
                    f"invalid sort token {token!r}; use field:asc or field:desc",
                )
            field, direction = token.rsplit(":", 1)
            if field not in cls._JOURNAL_ENTRY_SORT_FIELDS:
                raise LedgerValidationError(f"unknown sort field: {field}")
            if direction not in ("asc", "desc"):
                raise LedgerValidationError(
                    f"invalid sort direction for {field!r}; use asc or desc",
                )
            clauses.append(f"{cls._JOURNAL_ENTRY_SORT_SQL[field]} {direction.upper()}")
            if field == "id":
                saw_id = True
        if not saw_id:
            clauses.append("je.id DESC")
        return "ORDER BY " + ", ".join(clauses)

    @classmethod
    def _parse_cheque_party_ids(
        cls,
        party_id_tokens: list[str] | None,
    ) -> tuple[list[int], bool]:
        if not party_id_tokens:
            return [], False
        ids: list[int] = []
        include_no_party = False
        for token in party_id_tokens:
            if token == "null":
                include_no_party = True
                continue
            try:
                party_id = int(token)
            except ValueError as exc:
                raise LedgerValidationError(
                    f"invalid party_ids token {token!r}; use positive integers or null",
                ) from exc
            if party_id <= 0:
                raise LedgerValidationError(
                    f"invalid party_ids token {token!r}; use positive integers or null",
                )
            ids.append(party_id)
        return ids, include_no_party

    @classmethod
    def _cheque_list_order_by(cls, sort_tokens: list[str] | None) -> str:
        # Default (no sort param): issue_date DESC, id DESC.
        # When the client sends sort keys, append id DESC (not ASC) if id is absent so
        # tie-breaking matches the default's "higher id wins" on equal prior keys.
        # See GitHub #193 / #191 comments (spec text originally said id:asc).
        if not sort_tokens:
            return "ORDER BY issue_date DESC, id DESC"
        clauses: list[str] = []
        saw_id = False
        for token in sort_tokens:
            if ":" not in token:
                raise LedgerValidationError(
                    f"invalid sort token {token!r}; use field:asc or field:desc",
                )
            field, direction = token.rsplit(":", 1)
            if field not in cls._CHEQUE_SORT_FIELDS:
                raise LedgerValidationError(f"unknown sort field: {field}")
            if direction not in ("asc", "desc"):
                raise LedgerValidationError(
                    f"invalid sort direction for {field!r}; use asc or desc",
                )
            clauses.append(f"{field} {direction.upper()}")
            if field == "id":
                saw_id = True
        if not saw_id:
            clauses.append("id DESC")
        return "ORDER BY " + ", ".join(clauses)

    def list_cheques(
        self,
        *,
        list_status: Literal["open", "cleared", "void", "all"] | None = None,
        party_id_tokens: list[str] | None = None,
        credit_account_ids: list[int] | None = None,
        debit_account_ids: list[int] | None = None,
        issue_from_date: date | None = None,
        issue_to_date: date | None = None,
        cleared_from_date: date | None = None,
        cleared_to_date: date | None = None,
        min_amount: Decimal | None = None,
        max_amount: Decimal | None = None,
        summary_pattern: str | None = None,
        sort_tokens: list[str] | None = None,
    ) -> list[ChequeOut]:
        if issue_from_date is not None and issue_to_date is not None and issue_from_date > issue_to_date:
            raise LedgerValidationError("issue_from_date must not be after issue_to_date")
        if (
            cleared_from_date is not None
            and cleared_to_date is not None
            and cleared_from_date > cleared_to_date
        ):
            raise LedgerValidationError("cleared_from_date must not be after cleared_to_date")
        if min_amount is not None and max_amount is not None and min_amount > max_amount:
            raise LedgerValidationError("min_amount must not be greater than max_amount")

        party_ids, include_no_party = self._parse_cheque_party_ids(party_id_tokens)

        conditions: list[str] = []
        params: list[object] = []

        if list_status is not None and list_status != "all":
            conditions.append("status = %s")
            params.append(list_status)

        if party_ids or include_no_party:
            party_parts: list[str] = []
            if party_ids:
                party_parts.append("party_id = ANY(%s)")
                params.append(party_ids)
            if include_no_party:
                party_parts.append("party_id IS NULL")
            conditions.append(f"({' OR '.join(party_parts)})")

        if credit_account_ids:
            conditions.append("credit_account_id = ANY(%s)")
            params.append(credit_account_ids)
        if debit_account_ids:
            conditions.append("debit_account_id = ANY(%s)")
            params.append(debit_account_ids)
        if issue_from_date is not None:
            conditions.append("issue_date >= %s")
            params.append(issue_from_date)
        if issue_to_date is not None:
            conditions.append("issue_date <= %s")
            params.append(issue_to_date)
        if cleared_from_date is not None:
            conditions.append("cleared_date IS NOT NULL AND cleared_date >= %s")
            params.append(cleared_from_date)
        if cleared_to_date is not None:
            conditions.append("cleared_date IS NOT NULL AND cleared_date <= %s")
            params.append(cleared_to_date)
        if min_amount is not None:
            conditions.append("amount >= %s")
            params.append(min_amount)
        if max_amount is not None:
            conditions.append("amount <= %s")
            params.append(max_amount)
        if summary_pattern is not None:
            pattern = summary_pattern.strip()
            if pattern:
                conditions.append("summary ~* %s")
                params.append(pattern)

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        order_by = self._cheque_list_order_by(sort_tokens)

        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                try:
                    cur.execute(
                        f"""
                        SELECT *
                        FROM cheques
                        {where_clause}
                        {order_by}
                        """,
                        params,
                    )
                except errors.InvalidRegularExpression as exc:
                    raise LedgerValidationError(
                        "summary is not a valid regular expression",
                    ) from exc
                return [ChequeOut.model_validate(r) for r in cur.fetchall()]

    def list_cheque_filter_options(self) -> ChequeFilterOptionsResponse:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT EXISTS (
                      SELECT 1 FROM cheques WHERE party_id IS NULL
                    ) AS has_no_party
                    """,
                )
                no_party_row = cur.fetchone()
                assert no_party_row is not None
                has_no_party = bool(no_party_row["has_no_party"])

                cur.execute(
                    """
                    SELECT DISTINCT c.party_id AS id, p.name AS name
                    FROM cheques c
                    INNER JOIN parties p ON p.id = c.party_id
                    WHERE c.party_id IS NOT NULL
                    ORDER BY p.name ASC, c.party_id ASC
                    """,
                )
                party_rows = cur.fetchall()

                cur.execute(
                    """
                    SELECT DISTINCT c.credit_account_id AS id, a.name AS name
                    FROM cheques c
                    INNER JOIN accounts a ON a.id = c.credit_account_id
                    ORDER BY a.name ASC, c.credit_account_id ASC
                    """,
                )
                credit_rows = cur.fetchall()

                cur.execute(
                    """
                    SELECT DISTINCT c.debit_account_id AS id, a.name AS name
                    FROM cheques c
                    INNER JOIN accounts a ON a.id = c.debit_account_id
                    ORDER BY a.name ASC, c.debit_account_id ASC
                    """,
                )
                debit_rows = cur.fetchall()

        parties: list[ChequeFilterOption] = []
        if has_no_party:
            parties.append(ChequeFilterOption(id=None, name="(no party)"))
        parties.extend(
            ChequeFilterOption(id=int(row["id"]), name=str(row["name"]))
            for row in party_rows
        )

        return ChequeFilterOptionsResponse(
            parties=parties,
            credit_accounts=[
                ChequeFilterOption(id=int(row["id"]), name=str(row["name"]))
                for row in credit_rows
            ],
            debit_accounts=[
                ChequeFilterOption(id=int(row["id"]), name=str(row["name"]))
                for row in debit_rows
            ],
        )

    def get_cheque(self, cheque_id: int) -> ChequeOut:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT * FROM cheques WHERE id = %s", (cheque_id,))
                row = cur.fetchone()
        if not row:
            raise LedgerNotFoundError(f"cheque {cheque_id} not found")
        return ChequeOut.model_validate(row)

    def create_cheque(self, payload: ChequeCreate) -> ChequeOut:
        self._validate_summary(payload.summary)
        payload = payload.model_copy(update={"status": "open", "cleared_date": None})
        try:
            with self._connection_factory() as conn:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        # New cheque: both sides are being set, so always validate eligibility.
                        self._assert_cheque_credit_account(cur, payload.credit_account_id)
                        self._assert_cheque_debit_account(cur, payload.debit_account_id)
                        if payload.party_id is not None:
                            cur.execute(
                                "SELECT 1 FROM parties WHERE id = %s",
                                (payload.party_id,),
                            )
                            if not cur.fetchone():
                                raise LedgerValidationError("party_id not found")
                        cur.execute(
                            """
                            INSERT INTO cheques (
                              credit_account_id, debit_account_id, summary, cheque_number,
                              issue_date, cleared_date, amount, party_id, status
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                            RETURNING *
                            """,
                            (
                                payload.credit_account_id,
                                payload.debit_account_id,
                                payload.summary.strip(),
                                payload.cheque_number,
                                payload.issue_date,
                                payload.cleared_date,
                                payload.amount,
                                payload.party_id,
                                payload.status,
                            ),
                        )
                        row = cur.fetchone()
                        # Last-used auto-write (#105): both sides updated for create.
                        self._write_cheque_default_accounts(
                            cur,
                            credit_account_id=payload.credit_account_id,
                            debit_account_id=payload.debit_account_id,
                        )
        except errors.UniqueViolation as exc:
            raise LedgerConflictError(
                "an open cheque with this number already exists for the credit account",
            ) from exc
        except errors.ForeignKeyViolation as exc:
            raise LedgerValidationError("cheque references unknown account or party") from exc
        return ChequeOut.model_validate(row)

    def _max_cheque_series_count(self, cur) -> int:
        cur.execute("SELECT max_cheque_series_count FROM ledger_settings WHERE id = 1")
        row = cur.fetchone()
        if not row:
            raise LedgerValidationError("ledger settings row is missing")
        return int(row["max_cheque_series_count"])

    def _cheque_series_issue_dates(self, payload: ChequeSeriesCreate) -> list[date]:
        sched = payload.schedule
        increment = DateIncrement(sched.increment_unit, sched.increment_n)
        kwargs: dict = {"increment": increment}
        if sched.count is not None:
            kwargs["count"] = sched.count
        else:
            kwargs["end"] = sched.end_date
        return generate_schedule(payload.starting_issue_date, **kwargs)

    def preview_cheque_series(self, payload: ChequeSeriesCreate) -> ChequeSeriesPreviewOut:
        self._validate_summary(payload.summary)
        issue_dates = self._cheque_series_issue_dates(payload)
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                max_allowed = self._max_cheque_series_count(cur)
        if len(issue_dates) > max_allowed:
            raise LedgerValidationError(
                f"series would create {len(issue_dates)} cheques; maximum is {max_allowed}",
            )
        rows = self._cheque_series_preview_rows(payload, issue_dates)
        return ChequeSeriesPreviewOut(
            rows=rows,
            series_count=len(rows),
            max_allowed=max_allowed,
        )

    def _cheque_series_preview_rows(
        self,
        payload: ChequeSeriesCreate,
        issue_dates: list[date],
    ) -> list[ChequeSeriesPreviewRow]:
        numbers = [payload.starting_cheque_number + i for i in range(len(issue_dates))]
        conflicts: set[int] = set()
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT cheque_number
                    FROM cheques
                    WHERE credit_account_id = %s
                      AND status = 'open'
                      AND cheque_number = ANY(%s)
                    """,
                    (payload.credit_account_id, numbers),
                )
                conflicts = {int(r["cheque_number"]) for r in cur.fetchall()}
        return [
            ChequeSeriesPreviewRow(
                cheque_number=numbers[i],
                issue_date=issue_dates[i],
                amount=payload.amount,
                number_conflict=numbers[i] in conflicts,
            )
            for i in range(len(issue_dates))
        ]

    def create_cheque_series(self, payload: ChequeSeriesCreate) -> list[ChequeOut]:
        self._validate_summary(payload.summary)
        issue_dates = self._cheque_series_issue_dates(payload)
        preview_rows = self._cheque_series_preview_rows(payload, issue_dates)
        if any(r.number_conflict for r in preview_rows):
            raise LedgerConflictError(
                "an open cheque with this number already exists for the credit account",
            )
        try:
            with self._connection_factory() as conn:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        max_allowed = self._max_cheque_series_count(cur)
                        if len(issue_dates) > max_allowed:
                            raise LedgerValidationError(
                                f"series would create {len(issue_dates)} cheques; maximum is {max_allowed}",
                            )
                        self._assert_cheque_credit_account(cur, payload.credit_account_id)
                        self._assert_cheque_debit_account(cur, payload.debit_account_id)
                        if payload.party_id is not None:
                            cur.execute(
                                "SELECT 1 FROM parties WHERE id = %s",
                                (payload.party_id,),
                            )
                            if not cur.fetchone():
                                raise LedgerValidationError("party_id not found")
                        created: list[ChequeOut] = []
                        summary = payload.summary.strip()
                        for i, issue_dt in enumerate(issue_dates):
                            cheque_number = payload.starting_cheque_number + i
                            cur.execute(
                                """
                                INSERT INTO cheques (
                                  credit_account_id, debit_account_id, summary, cheque_number,
                                  issue_date, cleared_date, amount, party_id, status
                                )
                                VALUES (%s, %s, %s, %s, %s, NULL, %s, %s, 'open')
                                RETURNING *
                                """,
                                (
                                    payload.credit_account_id,
                                    payload.debit_account_id,
                                    summary,
                                    cheque_number,
                                    issue_dt,
                                    payload.amount,
                                    payload.party_id,
                                ),
                            )
                            row = cur.fetchone()
                            created.append(ChequeOut.model_validate(row))
                        self._write_cheque_default_accounts(
                            cur,
                            credit_account_id=payload.credit_account_id,
                            debit_account_id=payload.debit_account_id,
                        )
        except errors.UniqueViolation as exc:
            raise LedgerConflictError(
                "an open cheque with this number already exists for the credit account",
            ) from exc
        except errors.ForeignKeyViolation as exc:
            raise LedgerValidationError("cheque references unknown account or party") from exc
        return created

    def update_cheque(self, cheque_id: int, payload: ChequeUpdate) -> ChequeOut:
        patch = payload.model_dump(exclude_unset=True)
        if not patch:
            raise LedgerValidationError("empty patch body")

        with self._connection_factory() as conn:
            with conn.transaction():
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute("SELECT * FROM cheques WHERE id = %s FOR UPDATE", (cheque_id,))
                    row = cur.fetchone()
                    if not row:
                        raise LedgerNotFoundError(f"cheque {cheque_id} not found")

                    merged = {**row, **patch}
                    old_status = str(row["status"])
                    new_status = str(merged.get("status", old_status))

                    if "status" in patch and new_status != old_status:
                        self._validate_cheque_api_status_change(
                            old_status,
                            new_status,
                            row,
                            patch,
                        )

                    if new_status == "cleared" and merged.get("cleared_date") is None:
                        merged["cleared_date"] = merged.get("issue_date", row["issue_date"])

                    if new_status in ("open", "void") and merged.get("cleared_date") is not None:
                        merged["cleared_date"] = None

                    if "summary" in patch:
                        self._validate_summary(patch["summary"])
                        merged["summary"] = patch["summary"].strip()

                    next_credit = int(merged["credit_account_id"])
                    next_debit = int(merged["debit_account_id"])
                    next_party = merged.get("party_id")
                    # #105: validate account eligibility only when the side is actually
                    # changing. Re-affirming a now-inactive/ineligible stored value is
                    # allowed so that inactive accounts don't break existing-cheque edits.
                    credit_changed = next_credit != int(row["credit_account_id"])
                    debit_changed = next_debit != int(row["debit_account_id"])
                    if credit_changed:
                        self._assert_cheque_credit_account(cur, next_credit)
                    if debit_changed:
                        self._assert_cheque_debit_account(cur, next_debit)
                    if next_party is not None:
                        cur.execute("SELECT 1 FROM parties WHERE id = %s", (next_party,))
                        if not cur.fetchone():
                            raise LedgerValidationError("party_id not found")

                    try:
                        cur.execute(
                            """
                            UPDATE cheques
                            SET credit_account_id = %s,
                                debit_account_id = %s,
                                summary = %s,
                                cheque_number = %s,
                                issue_date = %s,
                                cleared_date = %s,
                                amount = %s,
                                party_id = %s,
                                status = %s,
                                updated_at = NOW()
                            WHERE id = %s
                            RETURNING *
                            """,
                            (
                                next_credit,
                                next_debit,
                                merged["summary"],
                                int(merged["cheque_number"]),
                                merged["issue_date"],
                                merged["cleared_date"],
                                merged["amount"],
                                next_party,
                                new_status,
                                cheque_id,
                            ),
                        )
                        out = cur.fetchone()
                    except errors.UniqueViolation as exc:
                        raise LedgerConflictError(
                            "an open cheque with this number already exists for the credit account",
                        ) from exc
                    # Last-used auto-write (#105): per-side, only when that side changed.
                    self._write_cheque_default_accounts(
                        cur,
                        credit_account_id=next_credit if credit_changed else None,
                        debit_account_id=next_debit if debit_changed else None,
                    )
        return ChequeOut.model_validate(out)

    @staticmethod
    def _validate_cheque_api_status_change(
        old_status: str,
        new_status: str,
        _row: dict,
        patch: dict,
    ) -> None:
        if old_status == new_status:
            return
        if old_status == "cleared":
            raise LedgerValidationError(
                "cannot change status of a cleared cheque via the API; "
                "unlink or retarget the journal entry that clears it",
            )
        if old_status == "open" and new_status not in ("cleared", "void"):
            raise LedgerValidationError("invalid status transition from open")
        if old_status == "void":
            if new_status != "open":
                raise LedgerValidationError("void cheques may only return to open via the API")
        if new_status == "cleared" and old_status != "cleared":
            if patch.get("cleared_date") is None and old_status == "open":
                return
            if patch.get("cleared_date") is None and old_status != "open":
                raise LedgerValidationError("cleared_date is required when setting status to cleared")

    @staticmethod
    def _assert_cheque_credit_account(cur, account_id: int) -> None:
        """#105: cheque credit account must be an active asset account."""
        cur.execute(
            "SELECT type, is_active FROM accounts WHERE id = %s",
            (account_id,),
        )
        row = cur.fetchone()
        if not row:
            raise LedgerValidationError("credit_account_id not found")
        if not row["is_active"]:
            raise LedgerValidationError(
                "credit_account_id must reference an active account",
            )
        if row["type"] != "asset":
            raise LedgerValidationError(
                "credit_account_id must reference an asset account",
            )

    @staticmethod
    def _assert_cheque_debit_account(cur, account_id: int) -> None:
        """#105: cheque debit account must be active and not a suspense account."""
        cur.execute(
            "SELECT type, is_active FROM accounts WHERE id = %s",
            (account_id,),
        )
        row = cur.fetchone()
        if not row:
            raise LedgerValidationError("debit_account_id not found")
        if not row["is_active"]:
            raise LedgerValidationError(
                "debit_account_id must reference an active account",
            )
        if row["type"] == "suspense":
            raise LedgerValidationError(
                "debit_account_id must not reference a suspense account",
            )

    @staticmethod
    def _write_cheque_default_accounts(
        cur,
        *,
        credit_account_id: int | None,
        debit_account_id: int | None,
    ) -> None:
        """Persist last-used cheque defaults (#105).

        Each side is updated independently. ``None`` means *do not touch* (used by
        ``update_cheque`` when only one side actually changed). The cheque save has
        already validated whichever side(s) are supplied, so this helper writes the
        ids directly without re-running eligibility checks.
        """
        if credit_account_id is None and debit_account_id is None:
            return
        if credit_account_id is not None and debit_account_id is not None:
            cur.execute(
                """
                UPDATE ledger_settings
                SET default_cheque_credit_account_id = %s,
                    default_cheque_debit_account_id = %s,
                    updated_at = NOW()
                WHERE id = 1
                """,
                (credit_account_id, debit_account_id),
            )
        elif credit_account_id is not None:
            cur.execute(
                """
                UPDATE ledger_settings
                SET default_cheque_credit_account_id = %s,
                    updated_at = NOW()
                WHERE id = 1
                """,
                (credit_account_id,),
            )
        else:
            cur.execute(
                """
                UPDATE ledger_settings
                SET default_cheque_debit_account_id = %s,
                    updated_at = NOW()
                WHERE id = 1
                """,
                (debit_account_id,),
            )

    def _insert_journal_entry_as_new(
        self,
        cur: Any,
        payload: JournalEntryWrite,
        *,
        import_batch_id: int | None,
    ) -> int:
        self._assert_all_line_accounts_exist(cur, payload.lines)
        self._assert_all_line_parties_exist(cur, payload.lines)
        self._assert_journal_cheque_reference(cur, payload.cheque_id)
        if import_batch_id is None:
            self._assert_journal_cheque_clearing_dates(
                cur,
                cheque_id=payload.cheque_id,
                entry_date=payload.entry_date,
            )
        new_review = _coerce_new_review_messages(payload)
        if import_batch_id is None:
            cur.execute(
                """
                INSERT INTO journal_entries (
                  entry_date, summary, description, requires_review, cheque_id
                )
                VALUES (%s, %s, %s, FALSE, %s)
                RETURNING id
                """,
                (
                    payload.entry_date,
                    payload.summary.strip(),
                    payload.description,
                    payload.cheque_id,
                ),
            )
        else:
            cur.execute(
                """
                INSERT INTO journal_entries (
                  entry_date, summary, description, requires_review, cheque_id, import_batch_id
                )
                VALUES (%s, %s, %s, FALSE, %s, %s)
                RETURNING id
                """,
                (
                    payload.entry_date,
                    payload.summary.strip(),
                    payload.description,
                    payload.cheque_id,
                    import_batch_id,
                ),
            )
        entry_id = int(cur.fetchone()["id"])
        for line in payload.lines:
            self._assert_account_active(cur, line.account_id)
            self._assert_party_active(cur, line.party_id)
            cur.execute(
                """
                INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
                VALUES (%s, %s, %s, %s)
                """,
                (entry_id, line.account_id, line.party_id, line.amount),
            )
        self._assert_entry_balanced(cur, entry_id)
        self._insert_review_messages(cur, entry_id, new_review)
        self._sync_cheque_register_after_journal_save(
            cur,
            entry_date=payload.entry_date,
            new_cheque_id=payload.cheque_id,
            prev_cheque_id=None,
        )
        return entry_id

    def create_entry(self, payload: JournalEntryWrite) -> JournalEntryOut:
        self._validate_summary(payload.summary)
        self._validate_lines(payload.lines)
        _validate_review_request(payload, 0)
        try:
            with self._connection_factory() as conn:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        settings = self._fetch_settings_row(cur)
                        entry_id = self._insert_journal_entry_with_line_settlements(
                            cur,
                            payload,
                            import_batch_id=None,
                            settings=settings,
                        )
                        self._post_loan_interest(conn, self._entry_line_days(cur, [entry_id]))
                    return self.get_entry(entry_id, conn=conn)
        except (errors.RaiseException, errors.ForeignKeyViolation) as exc:
            _reraise_ledger_journal_db_error(exc)

    def preview_journal_entry_settlement(
        self,
        payload: JournalEntryWrite,
    ) -> JournalEntrySettlementPreviewOut | None:
        """Read-only settlement offer for a draft journal entry (#221)."""
        self._validate_summary(payload.summary)
        self._validate_lines(payload.lines)

        party_ids = sorted({line.party_id for line in payload.lines if line.party_id is not None})
        if len(party_ids) != 1:
            return None
        party_id = party_ids[0]

        accounts = self.list_accounts()
        accounts_by_id = {account.id: account for account in accounts}
        settings = self.get_ledger_settings()

        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT name FROM parties WHERE id = %s", (party_id,))
                party_row = cur.fetchone()
                if party_row is None:
                    return None
                party_name = str(party_row["name"])

        def list_obligations(
            pid: int,
            target_account_id: int,
            obligation_type: Literal["receivable", "payable"],
        ) -> list[AccrualObligationOut]:
            return self.list_obligations_for_import_settlement(
                party_id=pid,
                target_account_id=target_account_id,
                obligation_type=obligation_type,
            )

        return build_journal_entry_settlement_preview(
            payload,
            party_id=party_id,
            party_name=party_name,
            accounts_by_id=accounts_by_id,
            accounts_receivable_account_id=settings.accounts_receivable_account_id,
            accounts_payable_account_id=settings.accounts_payable_account_id,
            unearned_revenue_account_id=settings.unearned_revenue_account_id,
            prepaid_expenses_account_id=settings.prepaid_expenses_account_id,
            list_obligations=list_obligations,
        )

    def create_entries_batch(self, payloads: list[JournalEntryWrite]) -> list[JournalEntryOut]:
        if not payloads:
            return []
        for payload in payloads:
            self._validate_summary(payload.summary)
            self._validate_lines(payload.lines)
            _validate_review_request(payload, 0)
        created_ids: list[int] = []
        try:
            with self._connection_factory() as conn:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        settings = self._fetch_settings_row(cur)
                        for payload in payloads:
                            entry_id = self._insert_journal_entry_with_line_settlements(
                                cur,
                                payload,
                                import_batch_id=None,
                                settings=settings,
                            )
                            created_ids.append(entry_id)
                        self._post_loan_interest(conn, self._entry_line_days(cur, created_ids))
                    return [self.get_entry(entry_id, conn=conn) for entry_id in created_ids]
        except (errors.RaiseException, errors.ForeignKeyViolation) as exc:
            _reraise_ledger_journal_db_error(exc)

    @contextmanager
    def open_import_batch(
        self,
        *,
        basename: str,
        content_sha256: bytes,
        confirm_duplicate_content: bool,
    ):
        """Yield a posting context inside one transaction (batch row + per-row journal inserts)."""
        try:
            with self._connection_factory() as conn:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        if not confirm_duplicate_content:
                            cur.execute(
                                """
                                SELECT EXISTS(
                                  SELECT 1 FROM import_batches WHERE content_sha256 = %s
                                ) AS dup
                                """,
                                (content_sha256,),
                            )
                            if bool(cur.fetchone()["dup"]):
                                raise LedgerDuplicateImportContentError()
                        try:
                            cur.execute(
                                """
                                INSERT INTO import_batches (basename, content_sha256)
                                VALUES (%s, %s)
                                RETURNING id
                                """,
                                (basename, content_sha256),
                            )
                            batch_row = cur.fetchone()
                            assert batch_row is not None
                            batch_id = int(batch_row["id"])
                        except errors.UniqueViolation as exc:
                            if (
                                getattr(exc.diag, "constraint_name", None)
                                == "uq_import_batches_active_basename_ci"
                            ):
                                raise LedgerImportBasenameConflictError() from exc
                            raise
                        settings = self._fetch_settings_row(cur)
                        yield ImportBatchPostingContext(
                            batch_id=batch_id,
                            _service=self,
                            _conn=conn,
                            _cur=cur,
                            settings=settings,
                        )
        except (
            LedgerDuplicateImportContentError,
            LedgerImportBasenameConflictError,
            LedgerImportBatchEntryError,
        ):
            raise
        except (errors.RaiseException, errors.ForeignKeyViolation) as exc:
            _reraise_ledger_journal_db_error(exc)

    def create_import_batch_with_entries(
        self,
        *,
        basename: str,
        content_sha256: bytes,
        payloads: list[JournalEntryWrite],
        confirm_duplicate_content: bool,
    ) -> tuple[int, list[JournalEntryOut]]:
        if not payloads:
            raise LedgerValidationError("import batch requires at least one journal entry")
        try:
            with self.open_import_batch(
                basename=basename,
                content_sha256=content_sha256,
                confirm_duplicate_content=confirm_duplicate_content,
            ) as posting:
                created: list[JournalEntryOut] = []
                for entry_index, payload in enumerate(payloads):
                    try:
                        created.append(posting.insert_entry(payload))
                    except LedgerValidationError as exc:
                        raise LedgerImportBatchEntryError(entry_index, str(exc)) from exc
                return posting.batch_id, created
        except LedgerImportBatchEntryError:
            raise

    def list_import_batches(self, *, limit: int = 200) -> list[ImportBatchListItem]:
        if limit < 1 or limit > 500:
            raise LedgerValidationError("limit must be between 1 and 500")
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT ib.id,
                           ib.basename,
                           ib.loaded_at,
                           ib.is_active,
                           (
                               ib.is_active
                               AND ib.id = (
                                   SELECT ib2.id
                                   FROM import_batches ib2
                                   WHERE ib2.is_active
                                   ORDER BY ib2.loaded_at DESC, ib2.id DESC
                                   LIMIT 1
                               )
                           ) AS is_latest_loaded_import,
                           ib.created_by, ib.created_via, ib.created_at,
                           ib.updated_by, ib.updated_via, ib.updated_at
                    FROM import_batches ib
                    ORDER BY ib.loaded_at DESC, ib.id DESC
                    LIMIT %s
                    """,
                    (limit,),
                )
                rows = cur.fetchall()
        return [ImportBatchListItem.model_validate(r) for r in rows]

    def unload_import_batch(self, batch_id: int) -> None:
        """Remove a CSV import batch, its journal entries, and rolled-back load-induced links (#137 / #49)."""
        with self._connection_factory() as conn:
            with conn.transaction():
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute("SELECT id FROM import_batches WHERE id = %s", (batch_id,))
                    if not cur.fetchone():
                        raise LedgerNotFoundError(
                            f"import batch {batch_id} not found (it may have already been unloaded)",
                        )
                    cur.execute(
                        "SELECT id FROM journal_entries WHERE import_batch_id = %s",
                        (batch_id,),
                    )
                    batch_entry_ids = {int(r["id"]) for r in cur.fetchall()}
                    unloaded_days = self._entry_line_days(cur, batch_entry_ids)
                    settings = self._fetch_settings_row(cur)
                    if batch_entry_ids:
                        self._rollback_settlements_for_import_batch(cur, batch_entry_ids, settings)
                        cur.execute(
                            """
                            DELETE FROM accrual_obligations ao
                            WHERE ao.source_entry_id IN (
                                SELECT je.id
                                FROM journal_entries je
                                WHERE je.id = ANY(%s::bigint[])
                                  AND je.accrual_plan_id IS NULL
                            )
                               OR ao.source_line_id IN (
                                   SELECT jl.id
                                   FROM journal_lines jl
                                   INNER JOIN journal_entries je ON je.id = jl.entry_id
                                   WHERE je.id = ANY(%s::bigint[])
                                     AND je.accrual_plan_id IS NULL
                               )
                            """,
                            (list(batch_entry_ids), list(batch_entry_ids)),
                        )
                    cur.execute(
                        "SELECT id FROM journal_entries WHERE import_batch_id = %s",
                        (batch_id,),
                    )
                    entries_to_delete = [int(r["id"]) for r in cur.fetchall()]
                    cheque_ids: list[int | None] = []
                    for entry_id in sorted(entries_to_delete):
                        cur.execute(
                            "SELECT cheque_id FROM journal_entries WHERE id = %s FOR UPDATE",
                            (entry_id,),
                        )
                        row = cur.fetchone()
                        if not row:
                            continue
                        cheque_ids.append(row.get("cheque_id"))
                        cur.execute("DELETE FROM journal_entries WHERE id = %s", (entry_id,))
                    for cid in cheque_ids:
                        self._reopen_cleared_cheque_if_unreferenced(cur, cid)
                    cur.execute("DELETE FROM import_batches WHERE id = %s", (batch_id,))
                    self._post_loan_interest(conn, unloaded_days)

    def _rollback_settlements_for_import_batch(
        self,
        cur: Any,
        batch_entry_ids: set[int],
        settings: dict,
    ) -> None:
        if not batch_entry_ids:
            return
        cur.execute(
            """
            SELECT DISTINCT sa.entry_id
            FROM settlement_allocations sa
            WHERE sa.entry_id = ANY(%s::bigint[])
            ORDER BY sa.entry_id DESC
            """,
            (list(batch_entry_ids),),
        )
        for row in cur.fetchall():
            self._reverse_settlement_entry_for_import_unload(
                cur,
                int(row["entry_id"]),
                batch_entry_ids,
                settings,
            )

    def _reverse_settlement_allocations_for_entry(
        self,
        cur: Any,
        entry_id: int,
        settings: dict,
    ) -> None:
        """Reverse allocations and side effects for one entry; keep the journal entry (#271)."""
        self._reverse_settlement_entry_core(
            cur,
            entry_id,
            settings,
            batch_entry_ids=set(),
            finalize_import_unload=False,
        )

    def _reverse_settlement_entry_for_import_unload(
        self,
        cur: Any,
        entry_id: int,
        batch_entry_ids: set[int],
        settings: dict,
    ) -> None:
        self._reverse_settlement_entry_core(
            cur,
            entry_id,
            settings,
            batch_entry_ids=batch_entry_ids,
            finalize_import_unload=True,
        )

    def _reverse_settlement_entry_core(
        self,
        cur: Any,
        entry_id: int,
        settings: dict,
        *,
        batch_entry_ids: set[int],
        finalize_import_unload: bool,
    ) -> None:
        cur.execute(
            """
            SELECT id, obligation_id, amount
            FROM settlement_allocations
            WHERE entry_id = %s
            ORDER BY id ASC
            """,
            (entry_id,),
        )
        alloc_rows = cur.fetchall()
        if not alloc_rows:
            return

        obligation_ids = [int(r["obligation_id"]) for r in alloc_rows]
        allocation_by_id = {int(r["obligation_id"]): Decimal(r["amount"]) for r in alloc_rows}
        cur.execute(
            """
            SELECT ao.id,
                   ao.party_id,
                   ao.obligation_type,
                   ao.status,
                   ao.open_amount,
                   ao.original_amount,
                   ao.source_entry_id,
                   ao.source_line_id,
                   je.entry_date AS source_entry_date
            FROM accrual_obligations ao
            INNER JOIN journal_entries je ON je.id = ao.source_entry_id
            WHERE ao.id = ANY(%s::bigint[])
            FOR UPDATE OF ao
            """,
            (obligation_ids,),
        )
        by_id = {int(r["id"]): dict(r) for r in cur.fetchall()}
        obligations = [by_id[oid] for oid in obligation_ids if oid in by_id]
        if len(obligations) != len(obligation_ids):
            raise LedgerValidationError("settlement references missing obligation rows during import unload")

        settlement_type = self._settlement_type_from_obligations(obligations)
        cur.execute(
            """
            SELECT entry_date, accrual_plan_id, import_batch_id
            FROM journal_entries
            WHERE id = %s
            """,
            (entry_id,),
        )
        entry_header = cur.fetchone()
        if not entry_header:
            raise LedgerValidationError(f"settlement entry {entry_id} missing during import unload")
        event_date = entry_header["entry_date"]
        party_id = int(obligations[0]["party_id"])
        cash_account_id, cash_amount = self._cash_line_for_settlement_entry(
            cur,
            entry_id,
            party_id,
            settlement_type,
        )
        allocated_total = sum(allocation_by_id.values(), Decimal("0"))

        self._restore_obligations_after_settlement_unload(cur, obligations, allocation_by_id)
        cur.execute("DELETE FROM settlement_allocations WHERE entry_id = %s", (entry_id,))

        if settlement_type == "payment":
            collapse = (
                entry_header.get("accrual_plan_id") is not None
                and self._allocations_all_same_accrual_day(
                    obligations, allocation_by_id, event_date
                )
            )
            if collapse:
                unapplied = cash_amount - allocated_total
                prepaid_id = settings.get("prepaid_expenses_account_id")
                if unapplied > Decimal("0") and prepaid_id is not None:
                    self._reverse_append_cash_prepaid(
                        cur,
                        entry_id,
                        party_id,
                        cash_account_id,
                        int(prepaid_id),
                        unapplied,
                    )
                ap_id = settings["accounts_payable_account_id"]
                for ob in reversed(obligations):
                    amt = allocation_by_id.get(int(ob["id"]), Decimal("0"))
                    if amt <= Decimal("0"):
                        continue
                    self._reverse_same_day_settle_payable_obligation(
                        cur,
                        ob,
                        amt,
                        cash_account_id,
                        int(ap_id),
                    )
                self._maybe_finalize_settlement_entry_after_import_unload(
                    cur,
                    entry_id,
                    entry_header,
                    batch_entry_ids,
                    finalize_import_unload=finalize_import_unload,
                )
                return

            for ob in reversed(obligations):
                amt = allocation_by_id.get(int(ob["id"]), Decimal("0"))
                sd = ob.get("source_entry_date")
                if sd is not None and sd > event_date and amt > Decimal("0"):
                    self._reverse_early_payment_line_reclassification(cur, ob, amt, settings)

            self._maybe_finalize_settlement_entry_after_import_unload(
                cur,
                entry_id,
                entry_header,
                batch_entry_ids,
                finalize_import_unload=finalize_import_unload,
            )
            return

        collapse = (
            entry_header.get("accrual_plan_id") is not None
            and self._allocations_all_same_accrual_day(obligations, allocation_by_id, event_date)
        )

        if collapse:
            unapplied = cash_amount - allocated_total
            ur_id = settings.get("unearned_revenue_account_id")
            if unapplied > Decimal("0") and ur_id is not None:
                self._reverse_append_cash_unearned(
                    cur,
                    entry_id,
                    party_id,
                    cash_account_id,
                    int(ur_id),
                    unapplied,
                )
            ar_id = settings["accounts_receivable_account_id"]
            for ob in reversed(obligations):
                amt = allocation_by_id.get(int(ob["id"]), Decimal("0"))
                if amt <= Decimal("0"):
                    continue
                self._reverse_same_day_settle_receivable_obligation(
                    cur,
                    ob,
                    amt,
                    cash_account_id,
                    int(ar_id),
                )
            self._maybe_finalize_settlement_entry_after_import_unload(
                cur,
                entry_id,
                entry_header,
                batch_entry_ids,
                finalize_import_unload=finalize_import_unload,
            )
            return

        for ob in reversed(obligations):
            amt = allocation_by_id.get(int(ob["id"]), Decimal("0"))
            sd = ob.get("source_entry_date")
            if sd is not None and sd > event_date and amt > Decimal("0"):
                self._reverse_early_receipt_line_reclassification(cur, ob, amt, settings)

        self._maybe_finalize_settlement_entry_after_import_unload(
            cur,
            entry_id,
            entry_header,
            batch_entry_ids,
            finalize_import_unload=finalize_import_unload,
        )

    @staticmethod
    def _maybe_finalize_settlement_entry_after_import_unload(
        cur: Any,
        entry_id: int,
        entry_header: dict,
        batch_entry_ids: set[int],
        *,
        finalize_import_unload: bool,
    ) -> None:
        if finalize_import_unload:
            LedgerService._finalize_settlement_entry_after_import_unload(
                cur,
                entry_id,
                entry_header,
                batch_entry_ids,
            )

    @staticmethod
    def _settlement_type_from_obligations(obligations: list[dict]) -> str:
        types = {str(ob["obligation_type"]) for ob in obligations}
        if types == {"receivable"}:
            return "receipt"
        if types == {"payable"}:
            return "payment"
        raise LedgerValidationError(
            f"cannot derive settlement type from mixed obligation types: {sorted(types)!r}"
        )

    @staticmethod
    def _cash_line_for_settlement_entry(
        cur: Any,
        entry_id: int,
        party_id: int,
        settlement_type: str,
    ) -> tuple[int, Decimal]:
        """Locate the non-settlement cash/bank line for reversal (#271 / unallocated import)."""
        cur.execute(
            """
            SELECT account_id, amount, party_id, settlement_allocation_id
            FROM journal_lines
            WHERE entry_id = %s
            ORDER BY id ASC
            """,
            (entry_id,),
        )
        rows = cur.fetchall()

        def _matches_cash_line(row: dict) -> bool:
            amount = Decimal(row["amount"])
            if settlement_type == "receipt":
                return amount > Decimal("0")
            return amount < Decimal("0")

        for row in rows:
            if row["party_id"] == party_id and _matches_cash_line(row):
                amount = Decimal(row["amount"])
                return (
                    int(row["account_id"]),
                    amount if settlement_type == "receipt" else -amount,
                )

        for row in rows:
            if _matches_cash_line(row):
                amount = Decimal(row["amount"])
                return (
                    int(row["account_id"]),
                    amount if settlement_type == "receipt" else -amount,
                )

        raise LedgerValidationError(
            f"cannot locate cash line on settlement entry {entry_id} during import unload"
        )

    @staticmethod
    def _restore_obligations_after_settlement_unload(
        cur: Any,
        obligations: list[dict],
        allocation_by_id: dict[int, Decimal],
    ) -> None:
        for ob in obligations:
            oid = int(ob["id"])
            alloc_amt = allocation_by_id.get(oid, Decimal("0"))
            if alloc_amt <= Decimal("0"):
                continue
            open_after = Decimal(ob["open_amount"]) + alloc_amt
            original = Decimal(ob["original_amount"])
            if open_after > original:
                raise LedgerValidationError(
                    f"obligation {oid} would exceed original_amount during settlement unload"
                )
            if open_after == original:
                new_status = "open"
            elif open_after == Decimal("0"):
                new_status = "settled"
            else:
                new_status = "partially_settled"
            cur.execute(
                """
                UPDATE accrual_obligations
                SET open_amount = %s, status = %s, updated_at = NOW()
                WHERE id = %s
                """,
                (open_after, new_status, oid),
            )

    @staticmethod
    def _finalize_settlement_entry_after_import_unload(
        cur: Any,
        entry_id: int,
        entry_header: dict,
        batch_entry_ids: set[int],
    ) -> None:
        if entry_header.get("accrual_plan_id") is not None:
            if entry_header.get("import_batch_id") is not None:
                cur.execute(
                    """
                    UPDATE journal_entries
                    SET import_batch_id = NULL, updated_at = NOW()
                    WHERE id = %s
                    """,
                    (entry_id,),
                )
            return
        if entry_id in batch_entry_ids:
            return
        cur.execute("DELETE FROM journal_entries WHERE id = %s", (entry_id,))

    @staticmethod
    def _reverse_append_cash_unearned(
        cur: Any,
        entry_id: int,
        party_id: int,
        cash_account_id: int,
        unearned_account_id: int,
        unapplied: Decimal,
    ) -> None:
        cur.execute(
            """
            DELETE FROM journal_lines
            WHERE id = (
                SELECT jl.id
                FROM journal_lines jl
                WHERE jl.entry_id = %s
                  AND jl.account_id = %s
                  AND jl.party_id IS NOT DISTINCT FROM %s
                  AND jl.amount = %s
                ORDER BY jl.id DESC
                LIMIT 1
            )
            """,
            (entry_id, unearned_account_id, party_id, -unapplied),
        )
        cur.execute(
            """
            DELETE FROM journal_lines
            WHERE id = (
                SELECT jl.id
                FROM journal_lines jl
                WHERE jl.entry_id = %s
                  AND jl.account_id = %s
                  AND jl.party_id IS NOT DISTINCT FROM %s
                  AND jl.amount = %s
                ORDER BY jl.id DESC
                LIMIT 1
            )
            """,
            (entry_id, cash_account_id, party_id, unapplied),
        )

    @staticmethod
    def _reverse_append_cash_prepaid(
        cur: Any,
        entry_id: int,
        party_id: int,
        cash_account_id: int,
        prepaid_account_id: int,
        unapplied: Decimal,
    ) -> None:
        cur.execute(
            """
            DELETE FROM journal_lines
            WHERE id = (
                SELECT jl.id
                FROM journal_lines jl
                WHERE jl.entry_id = %s
                  AND jl.account_id = %s
                  AND jl.party_id IS NOT DISTINCT FROM %s
                  AND jl.amount = %s
                ORDER BY jl.id DESC
                LIMIT 1
            )
            """,
            (entry_id, prepaid_account_id, party_id, unapplied),
        )
        cur.execute(
            """
            DELETE FROM journal_lines
            WHERE id = (
                SELECT jl.id
                FROM journal_lines jl
                WHERE jl.entry_id = %s
                  AND jl.account_id = %s
                  AND jl.party_id IS NOT DISTINCT FROM %s
                  AND jl.amount = %s
                ORDER BY jl.id DESC
                LIMIT 1
            )
            """,
            (entry_id, cash_account_id, party_id, -unapplied),
        )

    @staticmethod
    def _reverse_same_day_settle_receivable_obligation(
        cur: Any,
        obligation: dict,
        allocation_amount: Decimal,
        cash_account_id: int,
        ar_account_id: int,
    ) -> None:
        sl_id = obligation.get("source_line_id")
        if sl_id is None:
            raise LedgerValidationError("cannot reverse same-day settlement: obligation missing source line")
        cur.execute(
            """
            SELECT id, entry_id, party_id, account_id, amount
            FROM journal_lines
            WHERE id = %s
            FOR UPDATE
            """,
            (sl_id,),
        )
        line = cur.fetchone()
        if not line:
            raise LedgerValidationError("cannot reverse same-day settlement: source line missing")
        entry_id = int(line["entry_id"])
        party_id = line["party_id"]
        if line["account_id"] == cash_account_id:
            cur.execute(
                """
                UPDATE journal_lines
                SET account_id = %s
                WHERE id = %s
                """,
                (ar_account_id, sl_id),
            )
            return
        sign = Decimal("1") if Decimal(line["amount"]) >= 0 else Decimal("-1")
        target_amt = sign * allocation_amount
        cur.execute(
            """
            SELECT jl.id, jl.amount
            FROM journal_lines jl
            WHERE jl.entry_id = %s
              AND jl.account_id = %s
              AND jl.party_id IS NOT DISTINCT FROM %s
              AND jl.id <> %s
              AND jl.amount = %s
            ORDER BY jl.id DESC
            LIMIT 1
            """,
            (entry_id, cash_account_id, party_id, sl_id, target_amt),
        )
        cash_row = cur.fetchone()
        if not cash_row:
            raise LedgerValidationError("cannot reverse same-day partial settlement: cash line not found")
        allocated_signed = Decimal(cash_row["amount"])
        cash_line_id = int(cash_row["id"])
        cur.execute("DELETE FROM journal_lines WHERE id = %s", (cash_line_id,))
        new_amt = Decimal(line["amount"]) + allocated_signed
        cur.execute(
            """
            UPDATE journal_lines
            SET amount = %s
            WHERE id = %s
            """,
            (new_amt, sl_id),
        )

    @staticmethod
    def _reverse_same_day_settle_payable_obligation(
        cur: Any,
        obligation: dict,
        allocation_amount: Decimal,
        cash_account_id: int,
        ap_account_id: int,
    ) -> None:
        sl_id = obligation.get("source_line_id")
        if sl_id is None:
            raise LedgerValidationError("cannot reverse same-day settlement: obligation missing source line")
        cur.execute(
            """
            SELECT id, entry_id, party_id, account_id, amount
            FROM journal_lines
            WHERE id = %s
            FOR UPDATE
            """,
            (sl_id,),
        )
        line = cur.fetchone()
        if not line:
            raise LedgerValidationError("cannot reverse same-day settlement: source line missing")
        entry_id = int(line["entry_id"])
        party_id = line["party_id"]
        if line["account_id"] == cash_account_id:
            cur.execute(
                """
                UPDATE journal_lines
                SET account_id = %s
                WHERE id = %s
                """,
                (ap_account_id, sl_id),
            )
            return
        sign = Decimal("1") if Decimal(line["amount"]) >= 0 else Decimal("-1")
        target_amt = sign * allocation_amount
        cur.execute(
            """
            SELECT jl.id, jl.amount
            FROM journal_lines jl
            WHERE jl.entry_id = %s
              AND jl.account_id = %s
              AND jl.party_id IS NOT DISTINCT FROM %s
              AND jl.id <> %s
              AND jl.amount = %s
            ORDER BY jl.id DESC
            LIMIT 1
            """,
            (entry_id, cash_account_id, party_id, sl_id, target_amt),
        )
        cash_row = cur.fetchone()
        if not cash_row:
            raise LedgerValidationError("cannot reverse same-day partial settlement: cash line not found")
        allocated_signed = Decimal(cash_row["amount"])
        cash_line_id = int(cash_row["id"])
        cur.execute("DELETE FROM journal_lines WHERE id = %s", (cash_line_id,))
        new_amt = Decimal(line["amount"]) + allocated_signed
        cur.execute(
            """
            UPDATE journal_lines
            SET amount = %s
            WHERE id = %s
            """,
            (new_amt, sl_id),
        )

    @staticmethod
    def _reverse_early_receipt_line_reclassification(
        cur: Any,
        obligation: dict,
        allocation_amount: Decimal,
        settings: dict,
    ) -> None:
        ar_id = settings["accounts_receivable_account_id"]
        ur_id = settings["unearned_revenue_account_id"]
        if ar_id is None or ur_id is None:
            raise LedgerValidationError("cannot reverse early receipt: A/R or unearned account not configured")
        sl_id = obligation.get("source_line_id")
        if sl_id is None:
            return
        cur.execute(
            """
            SELECT id, entry_id, party_id, account_id, amount
            FROM journal_lines
            WHERE id = %s
            FOR UPDATE
            """,
            (sl_id,),
        )
        line = cur.fetchone()
        if not line:
            return
        entry_id = int(line["entry_id"])
        party_id = line["party_id"]
        if line["account_id"] == ur_id:
            cur.execute(
                """
                UPDATE journal_lines
                SET account_id = %s
                WHERE id = %s
                """,
                (ar_id, sl_id),
            )
            return
        if line["account_id"] != ar_id:
            return
        cur.execute(
            """
            SELECT jl.id, jl.amount
            FROM journal_lines jl
            WHERE jl.entry_id = %s
              AND jl.account_id = %s
              AND jl.party_id IS NOT DISTINCT FROM %s
              AND jl.id <> %s
            ORDER BY jl.id ASC
            """,
            (entry_id, ur_id, party_id, sl_id),
        )
        ur_row = cur.fetchone()
        if not ur_row:
            return
        merged = Decimal(ur_row["amount"]) + Decimal(line["amount"])
        ur_line_id = int(ur_row["id"])
        cur.execute(
            """
            UPDATE journal_lines
            SET account_id = %s, amount = %s
            WHERE id = %s
            """,
            (ar_id, merged, ur_line_id),
        )
        cur.execute(
            """
            UPDATE accrual_obligations
            SET source_line_id = %s, updated_at = NOW()
            WHERE id = %s
            """,
            (ur_line_id, int(obligation["id"])),
        )
        cur.execute("DELETE FROM journal_lines WHERE id = %s", (sl_id,))

    @staticmethod
    def _reverse_early_payment_line_reclassification(
        cur: Any,
        obligation: dict,
        allocation_amount: Decimal,
        settings: dict,
    ) -> None:
        ap_id = settings["accounts_payable_account_id"]
        prepaid_id = settings["prepaid_expenses_account_id"]
        if ap_id is None or prepaid_id is None:
            raise LedgerValidationError("cannot reverse early payment: A/P or prepaid account not configured")
        sl_id = obligation.get("source_line_id")
        if sl_id is None:
            return
        cur.execute(
            """
            SELECT id, entry_id, party_id, account_id, amount
            FROM journal_lines
            WHERE id = %s
            FOR UPDATE
            """,
            (sl_id,),
        )
        line = cur.fetchone()
        if not line:
            return
        entry_id = int(line["entry_id"])
        party_id = line["party_id"]
        if line["account_id"] == prepaid_id:
            cur.execute(
                """
                UPDATE journal_lines
                SET account_id = %s
                WHERE id = %s
                """,
                (ap_id, sl_id),
            )
            return
        if line["account_id"] != ap_id:
            return
        cur.execute(
            """
            SELECT jl.id, jl.amount
            FROM journal_lines jl
            WHERE jl.entry_id = %s
              AND jl.account_id = %s
              AND jl.party_id IS NOT DISTINCT FROM %s
              AND jl.id <> %s
            ORDER BY jl.id ASC
            """,
            (entry_id, prepaid_id, party_id, sl_id),
        )
        prepaid_row = cur.fetchone()
        if not prepaid_row:
            return
        merged = Decimal(prepaid_row["amount"]) + Decimal(line["amount"])
        prepaid_line_id = int(prepaid_row["id"])
        cur.execute(
            """
            UPDATE journal_lines
            SET account_id = %s, amount = %s
            WHERE id = %s
            """,
            (ap_id, merged, prepaid_line_id),
        )
        cur.execute(
            """
            UPDATE accrual_obligations
            SET source_line_id = %s, updated_at = NOW()
            WHERE id = %s
            """,
            (prepaid_line_id, int(obligation["id"])),
        )
        cur.execute("DELETE FROM journal_lines WHERE id = %s", (sl_id,))

    @staticmethod
    def _update_journal_entry_header(cur: Any, entry_id: int, payload: JournalEntryWrite) -> None:
        cur.execute(
            """
            UPDATE journal_entries
            SET entry_date = %s,
                summary = %s,
                description = %s,
                cheque_id = %s,
                updated_at = NOW()
            WHERE id = %s
            """,
            (
                payload.entry_date,
                payload.summary.strip(),
                payload.description,
                payload.cheque_id,
                entry_id,
            ),
        )

    def _replace_journal_entry_lines(
        self,
        cur: Any,
        entry_id: int,
        payload: JournalEntryWrite,
        prior_pairs: Counter,
    ) -> None:
        cur.execute("DELETE FROM journal_lines WHERE entry_id = %s", (entry_id,))
        for line in payload.lines:
            key = (line.account_id, line.party_id)
            if prior_pairs[key] > 0:
                prior_pairs[key] -= 1
            else:
                self._assert_account_active(cur, line.account_id)
                self._assert_party_active(cur, line.party_id)
            cur.execute(
                """
                INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
                VALUES (%s, %s, %s, %s)
                """,
                (entry_id, line.account_id, line.party_id, line.amount),
            )

    def _update_entry_apply_settlements(
        self,
        cur: Any,
        entry_id: int,
        payload: JournalEntryWrite,
        settings: dict,
        prior_pairs: Counter,
        *,
        old_cheque_id: int | None,
    ) -> int:
        """Replace lines and apply obligation settlements on update (#271). May change entry_id on collapse."""
        allocation_by_id = self._allocation_by_id_from_settlement_lines(payload)
        obligations = self._load_obligations_by_ids_for_settlement(cur, list(allocation_by_id.keys()))
        settlement_type = self._settlement_type_from_obligations(obligations)
        self._validate_obligation_types_for_settlement(settlement_type, obligations)
        open_by_id = {row["id"]: Decimal(row["open_amount"]) for row in obligations}
        for oid, alloc in allocation_by_id.items():
            if alloc > open_by_id[oid]:
                ob_row = next(r for r in obligations if r["id"] == oid)
                ob_party = self._party_name_label(cur, int(ob_row["party_id"]))
                raise LedgerValidationError(
                    f"allocation {alloc} for obligation {oid} ({ob_party}) "
                    f"exceeds open amount {open_by_id[oid]}"
                )
        self._validate_settlement_line_accounts(
            cur,
            payload,
            obligations,
            allocation_by_id,
            settlement_type,
            settings,
        )

        collapse_same_day = self._eligible_for_same_day_receipt_collapse(
            payload,
            obligations,
            allocation_by_id,
            settings,
        )
        if not collapse_same_day:
            collapse_same_day = self._eligible_for_same_day_payment_collapse(
                payload,
                obligations,
                allocation_by_id,
                settings,
            )

        settlement_entry_id = entry_id
        prev_cheque_for_sync = old_cheque_id

        if collapse_same_day:
            obligation = obligations[0]
            alloc_amt = allocation_by_id[int(obligation["id"])]
            if settlement_type == "receipt":
                bridge_id = settings["accounts_receivable_account_id"]
                cash_line = next(
                    line
                    for line in payload.lines
                    if line.obligation_id is None and line.amount > Decimal("0")
                )
                self._same_day_settle_receivable_obligation(
                    cur,
                    obligation,
                    alloc_amt,
                    cash_line.account_id,
                    int(bridge_id),
                )
            else:
                bridge_id = settings["accounts_payable_account_id"]
                cash_line = next(
                    line
                    for line in payload.lines
                    if line.obligation_id is None and line.amount < Decimal("0")
                )
                self._same_day_settle_payable_obligation(
                    cur,
                    obligation,
                    alloc_amt,
                    cash_line.account_id,
                    int(bridge_id),
                )
            entry_id = int(obligation["source_entry_id"])
            cur.execute(
                "SELECT cheque_id FROM journal_entries WHERE id = %s",
                (entry_id,),
            )
            accrual_cheque_row = cur.fetchone()
            prev_cheque_for_sync = (
                accrual_cheque_row.get("cheque_id") if accrual_cheque_row else None
            )
            cur.execute("DELETE FROM journal_entries WHERE id = %s", (settlement_entry_id,))
            if old_cheque_id != payload.cheque_id and old_cheque_id is not None:
                self._reopen_cleared_cheque_if_unreferenced(cur, old_cheque_id)
            self._update_journal_entry_header(cur, entry_id, payload)
        else:
            if settlement_type == "receipt":
                _, early_allocated = self._split_receipt_allocations(
                    payload.entry_date,
                    obligations,
                    allocation_by_id,
                )
                if early_allocated > Decimal("0") and settings["unearned_revenue_account_id"] is None:
                    raise LedgerValidationError("configure unearned revenue account for early receipts")
            elif settlement_type == "payment":
                _, early_allocated = self._split_payment_allocations(
                    payload.entry_date,
                    obligations,
                    allocation_by_id,
                )
                if early_allocated > Decimal("0") and settings["prepaid_expenses_account_id"] is None:
                    raise LedgerValidationError("configure prepaid expenses account for early payments")
            self._update_journal_entry_header(cur, entry_id, payload)
            self._replace_journal_entry_lines(cur, entry_id, payload, prior_pairs)

        cash_line = next(
            line
            for line in payload.lines
            if line.obligation_id is None
            and (
                (settlement_type == "receipt" and line.amount > Decimal("0"))
                or (settlement_type == "payment" and line.amount < Decimal("0"))
            )
        )
        self._insert_settlement_allocations_and_update_obligations(
            cur,
            entry_id,
            obligations,
            allocation_by_id,
            journal_payload=None if collapse_same_day else payload,
            collapse_same_day=collapse_same_day,
            cash_account_id=int(cash_line.account_id),
        )
        self._relink_accrual_attachments_to_settlement_entry(
            cur,
            entry_id,
            obligations,
            allocation_by_id,
        )
        self._apply_early_settlement_reclassifications(
            cur,
            settlement_type=settlement_type,
            collapse_same_day=collapse_same_day,
            event_date=payload.entry_date,
            obligations=obligations,
            allocation_by_id=allocation_by_id,
            settings=settings,
        )
        self._assert_entry_balanced(cur, entry_id)
        if not collapse_same_day and old_cheque_id != payload.cheque_id and old_cheque_id is not None:
            self._reopen_cleared_cheque_if_unreferenced(cur, old_cheque_id)
        self._sync_cheque_register_after_journal_save(
            cur,
            entry_date=payload.entry_date,
            new_cheque_id=payload.cheque_id,
            prev_cheque_id=prev_cheque_for_sync,
        )
        return entry_id

    @staticmethod
    def _accrual_cash_settlement_lines(payload: JournalEntryWrite) -> list[JournalLineIn]:
        return [line for line in payload.lines if line.obligation_id is not None]

    @staticmethod
    def _allocation_by_id_from_accrual_cash_lines(payload: JournalEntryWrite) -> dict[int, Decimal]:
        allocation_by_id: dict[int, Decimal] = {}
        for line in LedgerService._accrual_cash_settlement_lines(payload):
            assert line.obligation_id is not None
            alloc = abs(line.amount)
            if alloc <= Decimal("0"):
                raise LedgerValidationError("obligation settlement amount must be non-zero")
            allocation_by_id[line.obligation_id] = (
                allocation_by_id.get(line.obligation_id, Decimal("0")) + alloc
            )
        return allocation_by_id

    @staticmethod
    def _normalize_accrual_put_payload(payload: JournalEntryWrite) -> JournalEntryWrite:
        non_zero = [line for line in payload.lines if line.amount != Decimal("0")]
        merged: dict[tuple[int, int | None, int | None], JournalLineIn] = {}
        order: list[tuple[int, int | None, int | None]] = []
        for line in non_zero:
            key = (line.account_id, line.party_id, line.obligation_id)
            if key in merged:
                merged[key] = JournalLineIn(
                    account_id=line.account_id,
                    party_id=line.party_id,
                    amount=merged[key].amount + line.amount,
                    obligation_id=line.obligation_id,
                )
            else:
                merged[key] = line
                order.append(key)
        return JournalEntryWrite(
            entry_date=payload.entry_date,
            summary=payload.summary,
            description=payload.description,
            lines=[merged[key] for key in order],
            requires_review=payload.requires_review,
            review_messages=payload.review_messages,
            cheque_id=payload.cheque_id,
        )

    def _load_accrual_obligation_for_entry(self, cur, entry_id: int) -> dict:
        cur.execute(
            """
            SELECT ao.id, ao.party_id, ao.obligation_type, ao.status, ao.open_amount,
                   ao.original_amount, ao.source_entry_id, ao.source_line_id,
                   ao.accrual_plan_id, je.entry_date AS source_entry_date
            FROM accrual_obligations ao
            INNER JOIN journal_entries je ON je.id = ao.source_entry_id
            WHERE ao.source_entry_id = %s
            FOR UPDATE OF ao
            """,
            (entry_id,),
        )
        row = cur.fetchone()
        if not row:
            raise LedgerValidationError(
                f"accrual journal entry {entry_id} has no linked obligation"
            )
        return dict(row)

    def _validate_accrual_cash_settlement_line_accounts(
        self,
        cur,
        payload: JournalEntryWrite,
        obligation: dict,
        allocation_by_id: dict[int, Decimal],
        settings: dict,
    ) -> None:
        settlement_type = (
            "receipt" if obligation["obligation_type"] == "receivable" else "payment"
        )
        party_id = int(obligation["party_id"])
        oid = int(obligation["id"])
        for line in self._accrual_cash_settlement_lines(payload):
            if line.obligation_id != oid:
                ob_party = self._party_name_label(cur, party_id)
                raise LedgerValidationError(
                    f"accrual entry only settles its own obligation {oid} ({ob_party}), "
                    f"not obligation {line.obligation_id}"
                )
            if line.party_id is not None and line.party_id != party_id:
                line_party = self._party_name_label(cur, line.party_id)
                ob_party = self._party_name_label(cur, party_id)
                raise LedgerValidationError(
                    f"obligation {oid} line party {line_party} "
                    f"does not match obligation party {ob_party}"
                )
            cur.execute(
                "SELECT name, type FROM accounts WHERE id = %s",
                (line.account_id,),
            )
            acct = cur.fetchone()
            if not acct:
                raise LedgerValidationError("journal line references unknown account")
            if acct["type"] not in ("asset", "liability"):
                raise LedgerValidationError(
                    f"accrual settlement cash line must use an asset or liability account, "
                    f'not "{acct["name"]}" ({acct["type"]})'
                )
            ar_id = settings.get("accounts_receivable_account_id")
            ap_id = settings.get("accounts_payable_account_id")
            if ar_id is not None and line.account_id == int(ar_id):
                raise LedgerValidationError(
                    "obligation_id must be on cash settlement lines, not accounts receivable"
                )
            if ap_id is not None and line.account_id == int(ap_id):
                raise LedgerValidationError(
                    "obligation_id must be on cash settlement lines, not accounts payable"
                )
            alloc = abs(line.amount)
            if settlement_type == "receipt":
                if line.amount <= Decimal("0"):
                    raise LedgerValidationError(
                        f"receipt settlement cash for obligation {oid} must be positive"
                    )
            elif line.amount >= Decimal("0"):
                raise LedgerValidationError(
                    f"payment settlement cash for obligation {oid} must be negative"
                )
            if alloc > allocation_by_id[oid]:
                raise LedgerValidationError(
                    "accrual settlement cash line exceeds total allocation for obligation"
                )

    def _validate_accrual_entry_put_payload(
        self,
        cur,
        entry_id: int,
        payload: JournalEntryWrite,
        obligation: dict,
        *,
        open_amount_at_start: Decimal,
        entry_allocation_at_start: Decimal,
        entry_header: dict,
        plan_row: dict,
    ) -> None:
        if payload.entry_date != entry_header["entry_date"]:
            raise LedgerValidationError("accrual journal entry date cannot be changed")
        if payload.summary.strip() != (entry_header["summary"] or "").strip():
            raise LedgerValidationError("accrual journal entry summary cannot be changed")
        if (payload.description or None) != (entry_header.get("description") or None):
            raise LedgerValidationError("accrual journal entry description cannot be changed")

        target_account_id = int(plan_row["target_account_id"])
        plan_amount = Decimal(plan_row["amount"])
        direction = str(plan_row["direction"])
        pnl_amount = -plan_amount if direction == "revenue" else plan_amount

        pnl_lines = [
            line
            for line in payload.lines
            if line.account_id == target_account_id and line.obligation_id is None
        ]
        if len(pnl_lines) != 1 or pnl_lines[0].amount != pnl_amount:
            raise LedgerValidationError("accrual P&L line cannot be changed")

        source_line_id = int(obligation["source_line_id"])
        cur.execute(
            """
            SELECT id, account_id, party_id, amount, settlement_allocation_id
            FROM journal_lines
            WHERE entry_id = %s
            ORDER BY id ASC
            """,
            (entry_id,),
        )
        db_lines = cur.fetchall()
        for db_line in db_lines:
            if int(db_line["id"]) == source_line_id:
                continue
            if int(db_line["account_id"]) == target_account_id:
                continue
            if db_line.get("settlement_allocation_id") is not None:
                continue
            matches = [
                line
                for line in payload.lines
                if line.obligation_id is None
                and line.account_id == int(db_line["account_id"])
                and line.party_id == db_line["party_id"]
                and line.amount == Decimal(db_line["amount"])
            ]
            if not matches:
                acct = self._account_name_label(cur, int(db_line["account_id"]))
                raise LedgerValidationError(
                    f"fixed accrual line on {acct} cannot be changed"
                )

        allocation_by_id = self._allocation_by_id_from_accrual_cash_lines(payload)
        cash_lines = self._accrual_cash_settlement_lines(payload)
        if allocation_by_id:
            settings = self._fetch_settings_row(cur)
            self._validate_accrual_cash_settlement_line_accounts(
                cur,
                payload,
                obligation,
                allocation_by_id,
                settings,
            )
            total_new = sum(allocation_by_id.values(), Decimal("0"))
            cap = open_amount_at_start + entry_allocation_at_start
            if total_new > cap:
                raise LedgerValidationError(
                    f"accrual settlement total {total_new} exceeds allowed amount {cap}"
                )

        non_zero_cash = [line for line in cash_lines if line.amount != Decimal("0")]
        if payload.cheque_id is not None and len(non_zero_cash) != 1:
            raise LedgerValidationError(
                "cheque_id is only allowed when exactly one non-zero settlement cash line is present"
            )

    def _reverse_accrual_entry_allocations(
        self,
        cur: Any,
        entry_id: int,
        settings: dict,
    ) -> None:
        cur.execute(
            """
            SELECT id, obligation_id, amount
            FROM settlement_allocations
            WHERE entry_id = %s
            ORDER BY id ASC
            """,
            (entry_id,),
        )
        alloc_rows = cur.fetchall()
        if not alloc_rows:
            return

        obligation_ids = [int(r["obligation_id"]) for r in alloc_rows]
        allocation_by_id = {int(r["obligation_id"]): Decimal(r["amount"]) for r in alloc_rows}
        cur.execute(
            """
            SELECT ao.id, ao.party_id, ao.obligation_type, ao.status, ao.open_amount,
                   ao.original_amount, ao.source_entry_id, ao.source_line_id
            FROM accrual_obligations ao
            WHERE ao.id = ANY(%s::bigint[])
            FOR UPDATE OF ao
            """,
            (obligation_ids,),
        )
        by_id = {int(r["id"]): dict(r) for r in cur.fetchall()}
        obligations = [by_id[oid] for oid in obligation_ids if oid in by_id]
        settlement_type = self._settlement_type_from_obligations(obligations)

        self._restore_obligations_after_settlement_unload(cur, obligations, allocation_by_id)

        bridge_id = (
            int(settings["accounts_receivable_account_id"])
            if settlement_type == "receipt"
            else int(settings["accounts_payable_account_id"])
        )

        for alloc_row in reversed(alloc_rows):
            allocation_id = int(alloc_row["id"])
            obligation = by_id[int(alloc_row["obligation_id"])]
            cur.execute(
                """
                SELECT id, account_id, amount
                FROM journal_lines
                WHERE settlement_allocation_id = %s
                ORDER BY id DESC
                """,
                (allocation_id,),
            )
            linked = cur.fetchall()
            if linked:
                for line in linked:
                    cash_account_id = int(line["account_id"])
                    slice_amt = abs(Decimal(line["amount"]))
                    if settlement_type == "receipt":
                        self._reverse_same_day_settle_receivable_obligation(
                            cur,
                            obligation,
                            slice_amt,
                            cash_account_id,
                            bridge_id,
                        )
                    else:
                        self._reverse_same_day_settle_payable_obligation(
                            cur,
                            obligation,
                            slice_amt,
                            cash_account_id,
                            bridge_id,
                        )
            else:
                amt = Decimal(alloc_row["amount"])
                cash_account_id, _ = self._cash_line_for_settlement_entry(
                    cur,
                    entry_id,
                    int(obligation["party_id"]),
                    settlement_type,
                )
                if settlement_type == "receipt":
                    self._reverse_same_day_settle_receivable_obligation(
                        cur, obligation, amt, cash_account_id, bridge_id
                    )
                else:
                    self._reverse_same_day_settle_payable_obligation(
                        cur, obligation, amt, cash_account_id, bridge_id
                    )

        cur.execute("DELETE FROM settlement_allocations WHERE entry_id = %s", (entry_id,))

    def _apply_accrual_entry_cash_settlements(
        self,
        cur: Any,
        entry_id: int,
        payload: JournalEntryWrite,
        obligation: dict,
        settings: dict,
    ) -> None:
        settlement_type = (
            "receipt" if obligation["obligation_type"] == "receivable" else "payment"
        )
        if settlement_type == "receipt":
            bridge_id = int(settings["accounts_receivable_account_id"])
            for line in self._accrual_cash_settlement_lines(payload):
                self._same_day_settle_receivable_obligation(
                    cur,
                    obligation,
                    abs(line.amount),
                    line.account_id,
                    bridge_id,
                )
        else:
            bridge_id = int(settings["accounts_payable_account_id"])
            for line in self._accrual_cash_settlement_lines(payload):
                self._same_day_settle_payable_obligation(
                    cur,
                    obligation,
                    abs(line.amount),
                    line.account_id,
                    bridge_id,
                )

    @staticmethod
    def _cash_line_ids_for_accrual_allocation(
        cur: Any,
        entry_id: int,
        cash_lines: list[JournalLineIn],
    ) -> list[int]:
        line_ids: list[int] = []
        for line in cash_lines:
            cur.execute(
                """
                SELECT id
                FROM journal_lines
                WHERE entry_id = %s
                  AND account_id = %s
                  AND party_id IS NOT DISTINCT FROM %s
                  AND amount = %s
                  AND settlement_allocation_id IS NULL
                ORDER BY id DESC
                LIMIT 1
                """,
                (entry_id, line.account_id, line.party_id, line.amount),
            )
            row = cur.fetchone()
            if not row:
                raise LedgerValidationError(
                    "settlement cash line not found after applying accrual settlement"
                )
            line_ids.append(int(row["id"]))
        return line_ids

    @staticmethod
    def _link_settlement_allocation_to_cash_lines(
        cur: Any,
        allocation_id: int,
        line_ids: list[int],
    ) -> None:
        for line_id in line_ids:
            cur.execute(
                """
                UPDATE journal_lines
                SET settlement_allocation_id = %s
                WHERE id = %s
                  AND settlement_allocation_id IS NULL
                """,
                (allocation_id, line_id),
            )
            if cur.rowcount != 1:
                raise LedgerValidationError(
                    f"could not link settlement allocation {allocation_id} "
                    f"to journal line {line_id}"
                )

    def _insert_accrual_entry_settlement_allocations(
        self,
        cur: Any,
        entry_id: int,
        obligation: dict,
        payload: JournalEntryWrite,
    ) -> None:
        allocation_by_id = self._allocation_by_id_from_accrual_cash_lines(payload)
        cash_lines = self._accrual_cash_settlement_lines(payload)
        for oid, alloc_amt in allocation_by_id.items():
            if alloc_amt <= Decimal("0"):
                continue
            cur.execute(
                """
                INSERT INTO settlement_allocations (entry_id, obligation_id, amount)
                VALUES (%s, %s, %s)
                RETURNING id
                """,
                (entry_id, oid, alloc_amt),
            )
            allocation_id = int(cur.fetchone()["id"])
            obligation_cash_lines = [
                line for line in cash_lines if line.obligation_id == oid
            ]
            line_ids = self._cash_line_ids_for_accrual_allocation(
                cur, entry_id, obligation_cash_lines
            )
            self._link_settlement_allocation_to_cash_lines(cur, allocation_id, line_ids)

            open_after = Decimal(obligation["open_amount"]) - alloc_amt
            new_status = "settled" if open_after == Decimal("0") else "partially_settled"
            cur.execute(
                """
                UPDATE accrual_obligations
                SET open_amount = %s, status = %s, updated_at = NOW()
                WHERE id = %s
                """,
                (open_after, new_status, oid),
            )
            obligation["open_amount"] = open_after

    def _update_accrual_entry(
        self,
        cur: Any,
        entry_id: int,
        payload: JournalEntryWrite,
        settings: dict,
        *,
        old_cheque_id: int | None,
        new_review: list[str],
    ) -> int:
        obligation = self._load_accrual_obligation_for_entry(cur, entry_id)
        open_amount_at_start = Decimal(obligation["open_amount"])

        cur.execute(
            """
            SELECT entry_date, summary, description, accrual_plan_id
            FROM journal_entries
            WHERE id = %s
            """,
            (entry_id,),
        )
        entry_header = cur.fetchone()
        assert entry_header is not None

        cur.execute(
            """
            SELECT target_account_id, direction, amount
            FROM accrual_plans
            WHERE id = %s
            """,
            (entry_header["accrual_plan_id"],),
        )
        plan_row = cur.fetchone()
        if not plan_row:
            raise LedgerValidationError("accrual plan not found for journal entry")

        cur.execute(
            """
            SELECT COALESCE(SUM(amount), 0) AS total
            FROM settlement_allocations
            WHERE entry_id = %s
            """,
            (entry_id,),
        )
        entry_allocation_at_start = Decimal(cur.fetchone()["total"])

        normalized = self._normalize_accrual_put_payload(payload)
        self._validate_accrual_entry_put_payload(
            cur,
            entry_id,
            normalized,
            obligation,
            open_amount_at_start=open_amount_at_start,
            entry_allocation_at_start=entry_allocation_at_start,
            entry_header=entry_header,
            plan_row=plan_row,
        )

        self._reverse_accrual_entry_allocations(cur, entry_id, settings)
        obligation = self._load_accrual_obligation_for_entry(cur, entry_id)

        cash_settlement_lines = self._accrual_cash_settlement_lines(normalized)
        if cash_settlement_lines:
            self._apply_accrual_entry_cash_settlements(
                cur, entry_id, normalized, obligation, settings
            )
            self._insert_accrual_entry_settlement_allocations(
                cur, entry_id, obligation, normalized
            )

        if old_cheque_id != normalized.cheque_id:
            cur.execute(
                """
                UPDATE journal_entries
                SET cheque_id = %s, updated_at = NOW()
                WHERE id = %s
                """,
                (normalized.cheque_id, entry_id),
            )
            if old_cheque_id is not None:
                self._reopen_cleared_cheque_if_unreferenced(cur, old_cheque_id)

        self._assert_entry_balanced(cur, entry_id)
        self._sync_cheque_register_after_journal_save(
            cur,
            entry_date=normalized.entry_date,
            new_cheque_id=normalized.cheque_id,
            prev_cheque_id=old_cheque_id,
        )
        self._insert_review_messages(cur, entry_id, new_review)
        return entry_id

    def update_entry(self, entry_id: int, payload: JournalEntryWrite) -> JournalEntryOut:
        self._validate_summary(payload.summary)
        self._validate_lines(payload.lines)
        new_review = _coerce_new_review_messages(payload)
        try:
            with self._connection_factory() as conn:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        cur.execute(
                            """
                            SELECT COUNT(*)::int AS c
                            FROM journal_entry_review_messages
                            WHERE journal_entry_id = %s
                            """,
                            (entry_id,),
                        )
                        existing_review_ct = int(cur.fetchone()["c"])
                        _validate_review_request(payload, existing_review_ct)

                        self._assert_all_line_accounts_exist(cur, payload.lines)
                        self._assert_all_line_parties_exist(cur, payload.lines)
                        cur.execute(
                            """
                            SELECT je.cheque_id,
                                   je.accrual_plan_id,
                                   ap.name AS accrual_plan_name
                            FROM journal_entries je
                            LEFT JOIN accrual_plans ap ON ap.id = je.accrual_plan_id
                            WHERE je.id = %s
                            FOR UPDATE OF je
                            """,
                            (entry_id,),
                        )
                        prev_header = cur.fetchone()
                        if not prev_header:
                            raise LedgerNotFoundError(f"journal entry {entry_id} not found")
                        self._refuse_loan_owned_entry(cur, entry_id, "edited")
                        touched_days = self._entry_line_days(cur, [entry_id])
                        old_cheque_id = prev_header.get("cheque_id")

                        if prev_header.get("accrual_plan_id") is not None:
                            self._assert_journal_cheque_reference(cur, payload.cheque_id)
                            self._assert_journal_cheque_clearing_dates(
                                cur,
                                cheque_id=payload.cheque_id,
                                entry_date=payload.entry_date,
                            )
                            settings = self._fetch_settings_row(cur)
                            normalized = self._normalize_accrual_put_payload(payload)
                            self._validate_summary(normalized.summary)
                            self._validate_lines(normalized.lines)
                            self._assert_all_line_accounts_exist(cur, normalized.lines)
                            self._assert_all_line_parties_exist(cur, normalized.lines)
                            final_entry_id = self._update_accrual_entry(
                                cur,
                                entry_id,
                                normalized,
                                settings,
                                old_cheque_id=old_cheque_id,
                                new_review=new_review,
                            )
                            self._post_loan_interest(
                                conn, touched_days + self._entry_line_days(cur, [final_entry_id]),
                            )
                            return self.get_entry(final_entry_id, conn=conn)

                        self._assert_journal_cheque_reference(cur, payload.cheque_id)
                        self._assert_journal_cheque_clearing_dates(
                            cur,
                            cheque_id=payload.cheque_id,
                            entry_date=payload.entry_date,
                        )

                        settings = self._fetch_settings_row(cur)
                        self._reverse_settlement_allocations_for_entry(cur, entry_id, settings)

                        cur.execute(
                            """
                            SELECT account_id, party_id
                            FROM journal_lines
                            WHERE entry_id = %s
                            ORDER BY id
                            """,
                            (entry_id,),
                        )
                        prior_pairs = Counter(
                            (int(r["account_id"]), r["party_id"]) for r in cur.fetchall()
                        )

                        settlement_lines = self._settlement_lines_from_payload(payload)
                        if settlement_lines:
                            final_entry_id = self._update_entry_apply_settlements(
                                cur,
                                entry_id,
                                payload,
                                settings,
                                prior_pairs,
                                old_cheque_id=old_cheque_id,
                            )
                        else:
                            self._update_journal_entry_header(cur, entry_id, payload)
                            self._replace_journal_entry_lines(
                                cur, entry_id, payload, prior_pairs
                            )
                            self._assert_entry_balanced(cur, entry_id)
                            final_entry_id = entry_id
                            if old_cheque_id != payload.cheque_id and old_cheque_id is not None:
                                self._reopen_cleared_cheque_if_unreferenced(cur, old_cheque_id)
                            self._sync_cheque_register_after_journal_save(
                                cur,
                                entry_date=payload.entry_date,
                                new_cheque_id=payload.cheque_id,
                                prev_cheque_id=old_cheque_id,
                            )

                        self._insert_review_messages(cur, final_entry_id, new_review)
                        self._post_loan_interest(
                            conn, touched_days + self._entry_line_days(cur, [final_entry_id]),
                        )
                    return self.get_entry(final_entry_id, conn=conn)
        except (errors.RaiseException, errors.ForeignKeyViolation) as exc:
            _reraise_ledger_journal_db_error(exc)

    def delete_journal_entry_review_message(self, entry_id: int, message_id: int) -> None:
        with self._connection_factory() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT 1 FROM journal_entries WHERE id = %s",
                        (entry_id,),
                    )
                    if cur.fetchone() is None:
                        raise LedgerNotFoundError(f"journal entry {entry_id} not found")
                    cur.execute(
                        """
                        DELETE FROM journal_entry_review_messages
                        WHERE id = %s AND journal_entry_id = %s
                        """,
                        (message_id, entry_id),
                    )

    @staticmethod
    def _insert_review_messages(cur, entry_id: int, messages: list[str]) -> None:
        for msg in messages:
            cur.execute(
                """
                INSERT INTO journal_entry_review_messages (journal_entry_id, message)
                VALUES (%s, %s)
                """,
                (entry_id, msg),
            )

    # --- Loan-owned entries and the Loan posting hook (#381) ----------------------------------

    def create_loan_entry(self, payload: JournalEntryWrite, *, loan_id: int, kind: LoanEntryKind) -> int:
        """Post an entry the Loan ``loan_id`` owns (an Interest charge, say); returns its id.

        Only ``LoanService`` calls this. The posting hook doesn't run for it: the Loan is already
        working out its own entries.
        """
        self._validate_summary(payload.summary)
        self._validate_lines(payload.lines)
        try:
            with self._connection_factory() as conn:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        entry_id = self._insert_journal_entry_as_new(cur, payload, import_batch_id=None)
                        cur.execute(
                            "UPDATE journal_entries SET loan_id = %s, loan_entry_kind = %s WHERE id = %s",
                            (loan_id, kind, entry_id),
                        )
            return entry_id
        except (errors.RaiseException, errors.ForeignKeyViolation) as exc:
            _reraise_ledger_journal_db_error(exc)

    @staticmethod
    def _refuse_loan_owned_entry(cur: Any, entry_id: int, verb: str) -> None:
        cur.execute(
            """
            SELECT lo.name, je.loan_entry_kind
            FROM journal_entries je JOIN loans lo ON lo.id = je.loan_id
            WHERE je.id = %s
            """,
            (entry_id,),
        )
        owned = cur.fetchone()
        if owned is not None:
            kind = str(owned["loan_entry_kind"]).replace("_", " ")
            raise LedgerConflictError(
                f'journal entry {entry_id} is a {kind} owned by Loan "{owned["name"]}" and can\'t be {verb} '
                "in the journal; change the Loan instead"
            )

    @staticmethod
    def _entry_line_days(cur: Any, entry_ids: Iterable[int]) -> list[tuple[int, date]]:
        """(account, entry date) of every line of the entries, for the Loan posting hook."""
        cur.execute(
            """
            SELECT DISTINCT jl.account_id, je.entry_date
            FROM journal_lines jl JOIN journal_entries je ON je.id = jl.entry_id
            WHERE je.id = ANY(%s::bigint[])
            """,
            (list(entry_ids),),
        )
        return [(int(r["account_id"]), r["entry_date"]) for r in cur.fetchall()]

    @staticmethod
    def _accrual_plan_line_days(cur: Any, plan_id: int) -> list[tuple[int, date]]:
        """(account, entry date) of every line of the accrual plan's entries, for the Loan posting hook."""
        cur.execute(
            """
            SELECT DISTINCT jl.account_id, je.entry_date
            FROM journal_lines jl JOIN journal_entries je ON je.id = jl.entry_id
            WHERE je.accrual_plan_id = %s
            """,
            (plan_id,),
        )
        return [(int(r["account_id"]), r["entry_date"]) for r in cur.fetchall()]

    def _post_loan_interest(self, conn: Any, touched: list[tuple[int, date]]) -> None:
        """The Loan posting hook: Loans whose account these lines touch post their Interest charges.

        Runs on ``conn``, in the journal write's transaction and as its Actor. The Loan logic
        lives in ``LoanService``, which builds on this service (hence the late import).
        """
        if not touched:
            return
        from tallybadger.loans.service import LoanService

        LoanService(self, self._connection_factory).on_connection(conn).after_journal_write(touched)

    def delete_entry(self, entry_id: int) -> None:
        with self._connection_factory() as conn:
            with conn.transaction():
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute(
                        "SELECT cheque_id FROM journal_entries WHERE id = %s",
                        (entry_id,),
                    )
                    row = cur.fetchone()
                    if not row:
                        raise LedgerNotFoundError(f"journal entry {entry_id} not found")
                    self._refuse_loan_owned_entry(cur, entry_id, "deleted")
                    touched_days = self._entry_line_days(cur, [entry_id])
                    cheque_ref = row.get("cheque_id")
                    cur.execute("DELETE FROM journal_entries WHERE id = %s", (entry_id,))
                    self._reopen_cleared_cheque_if_unreferenced(cur, cheque_ref)
                    self._post_loan_interest(conn, touched_days)

    def get_entry(self, entry_id: int, conn=None) -> JournalEntryOut:
        owns_connection = conn is None
        if owns_connection:
            connection_cm = self._connection_factory()
            conn = connection_cm.__enter__()

        try:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT je.id, je.entry_date, je.summary, je.description, je.requires_review,
                           je.cheque_id, je.created_by, je.created_via, je.created_at, je.updated_by, je.updated_via, je.updated_at,
                           je.accrual_plan_id, ap.name AS accrual_plan_name,
                           je.loan_id, lo.name AS loan_name, je.loan_entry_kind
                    FROM journal_entries je
                    LEFT JOIN accrual_plans ap ON ap.id = je.accrual_plan_id
                    LEFT JOIN loans lo ON lo.id = je.loan_id
                    WHERE je.id = %s
                    """,
                    (entry_id,),
                )
                header = cur.fetchone()
                if not header:
                    raise LedgerNotFoundError(f"journal entry {entry_id} not found")

                cur.execute(
                    """
                    SELECT
                        jl.id,
                        jl.account_id,
                        jl.party_id,
                        jl.amount,
                        jl.settlement_allocation_id,
                        sa.obligation_id,
                        a.name AS account_name,
                        p.name AS party_name,
                        NULLIF(BTRIM(src_je.summary), '') AS obligation_source_entry_summary,
                        ap.target_account_id AS obligation_target_account_id
                    FROM journal_lines jl
                    INNER JOIN accounts a ON a.id = jl.account_id
                    LEFT JOIN parties p ON p.id = jl.party_id
                    LEFT JOIN settlement_allocations sa ON sa.id = jl.settlement_allocation_id
                    LEFT JOIN accrual_obligations ao ON ao.id = sa.obligation_id
                    LEFT JOIN journal_entries src_je ON src_je.id = ao.source_entry_id
                    LEFT JOIN accrual_plans ap ON ap.id = ao.accrual_plan_id
                    WHERE jl.entry_id = %s
                    ORDER BY jl.id ASC
                    """,
                    (entry_id,),
                )
                lines = [JournalLineOut.model_validate(row) for row in cur.fetchall()]

                cur.execute(
                    """
                    SELECT id, message, created_at
                    FROM journal_entry_review_messages
                    WHERE journal_entry_id = %s
                    ORDER BY id ASC
                    """,
                    (entry_id,),
                )
                review_rows = cur.fetchall()
                review_messages = [JournalEntryReviewMessageOut.model_validate(r) for r in review_rows]

                cur.execute(
                    """
                    SELECT id, obligation_id, amount
                    FROM settlement_allocations
                    WHERE entry_id = %s
                    ORDER BY id ASC
                    """,
                    (entry_id,),
                )
                settlement_allocations = [
                    JournalEntrySettlementAllocationOut.model_validate(row)
                    for row in cur.fetchall()
                ]

                source_obligation_id = None
                open_amount = None
                source_line_id = None
                if header.get("accrual_plan_id") is not None:
                    cur.execute(
                        """
                        SELECT id, open_amount, source_line_id
                        FROM accrual_obligations
                        WHERE source_entry_id = %s
                        LIMIT 1
                        """,
                        (entry_id,),
                    )
                    ob_row = cur.fetchone()
                    if ob_row:
                        source_obligation_id = int(ob_row["id"])
                        open_amount = Decimal(ob_row["open_amount"])
                        source_line_id = ob_row.get("source_line_id")
            return JournalEntryOut.model_validate(
                {
                    **header,
                    "lines": lines,
                    "review_messages": review_messages,
                    "settlement_allocations": settlement_allocations,
                    "source_obligation_id": source_obligation_id,
                    "open_amount": open_amount,
                    "source_line_id": source_line_id,
                },
            )
        finally:
            if owns_connection:
                connection_cm.__exit__(None, None, None)

    @staticmethod
    def _validate_lines(lines) -> None:
        if len(lines) < 2:
            raise LedgerValidationError("journal entry requires at least two lines")
        for line in lines:
            if line.account_id < 1:
                raise LedgerValidationError("every journal line must reference a valid account")
        if any(line.amount == Decimal("0") for line in lines):
            raise LedgerValidationError("journal line amounts must be non-zero")
        if sum(line.amount for line in lines) != Decimal("0"):
            raise LedgerValidationError("journal entry is not balanced")

    @staticmethod
    def _validate_summary(summary: str) -> None:
        if not summary.strip():
            raise LedgerValidationError("journal entry summary is required")

    @staticmethod
    def _assert_all_line_accounts_exist(cur, lines) -> None:
        account_ids = sorted({line.account_id for line in lines})
        cur.execute(
            "SELECT id FROM accounts WHERE id = ANY(%s)",
            (account_ids,),
        )
        found = {row["id"] for row in cur.fetchall()}
        missing = set(account_ids) - found
        if missing:
            raise LedgerValidationError("journal line references unknown account")

    @staticmethod
    def _assert_all_line_parties_exist(cur, lines) -> None:
        party_ids = sorted({line.party_id for line in lines if line.party_id is not None})
        if not party_ids:
            return
        cur.execute(
            "SELECT id FROM parties WHERE id = ANY(%s)",
            (party_ids,),
        )
        found = {row["id"] for row in cur.fetchall()}
        missing = set(party_ids) - found
        if missing:
            raise LedgerValidationError("journal line references unknown party")

    @staticmethod
    def _assert_entry_balanced(cur, entry_id: int) -> None:
        cur.execute(
            """
            SELECT COUNT(*) AS line_count, COALESCE(SUM(amount), 0) AS total
            FROM journal_lines
            WHERE entry_id = %s
            """,
            (entry_id,),
        )
        row = cur.fetchone()
        if row["line_count"] < 2:
            raise LedgerValidationError("journal entry requires at least two lines")
        if Decimal(row["total"]) != Decimal("0"):
            raise LedgerValidationError("journal entry is not balanced")

    @staticmethod
    def _assert_account_active(cur, account_id: int) -> None:
        cur.execute(
            "SELECT is_active FROM accounts WHERE id = %s",
            (account_id,),
        )
        row = cur.fetchone()
        if not row:
            raise LedgerValidationError("journal line references unknown account")
        if not row["is_active"]:
            raise LedgerValidationError(
                f"account {account_id} is deactivated; reactivate before posting"
            )

    @staticmethod
    def _assert_party_active(cur, party_id: int | None) -> None:
        if party_id is None:
            return
        cur.execute(
            "SELECT is_active FROM parties WHERE id = %s",
            (party_id,),
        )
        row = cur.fetchone()
        if not row:
            raise LedgerValidationError("journal line references unknown party")
        if not row["is_active"]:
            raise LedgerValidationError(
                f"party {party_id} is inactive; reactivate before posting"
            )

    @staticmethod
    def _ledger_setting_account_type_article(expected_type: str) -> str:
        indefinite = {
            "asset": "an asset",
            "liability": "a liability",
            "suspense": "a suspense",
            "equity": "an equity",
            "revenue": "a revenue",
            "expense": "an expense",
        }
        return indefinite[expected_type]

    @staticmethod
    def _ledger_setting_type_mismatch_message(
        setting_kind: str,
        setting_label: str,
        expected_type: str,
        account_name: str,
        account_id: int,
        actual_type: str,
    ) -> str:
        return (
            f'{setting_kind} "{setting_label}" requires '
            f"{LedgerService._ledger_setting_account_type_article(expected_type)} account. "
            f'"{account_name}" ({account_id}) is '
            f"{LedgerService._ledger_setting_account_type_article(actual_type)} account."
        )

    @staticmethod
    def _ledger_setting_not_found_message(
        setting_kind: str,
        setting_label: str,
        account_id: int,
    ) -> str:
        return f'{setting_kind} "{setting_label}": account id {account_id} was not found.'

    @staticmethod
    def _ledger_setting_inactive_message(
        setting_kind: str,
        setting_label: str,
        account_name: str,
        account_id: int,
    ) -> str:
        return (
            f'{setting_kind} "{setting_label}" cannot use deactivated account '
            f'"{account_name}" ({account_id}).'
        )

    @staticmethod
    def _ledger_setting_asset_or_liability_mismatch_message(
        setting_kind: str,
        setting_label: str,
        account_name: str,
        account_id: int,
        actual_type: str,
    ) -> str:
        return (
            f'{setting_kind} "{setting_label}" requires an asset or liability account. '
            f'"{account_name}" ({account_id}) is '
            f"{LedgerService._ledger_setting_account_type_article(actual_type)} account."
        )

    @staticmethod
    def _validate_ledger_settings_accounts(cur, payload, existing) -> None:
        fields_set = payload.model_fields_set
        type_rules: list[tuple[str, str, str, str]] = [
            ("accounts_receivable_account_id", "Accounts receivable", "asset", "Settlement role"),
            ("accounts_payable_account_id", "Accounts payable", "liability", "Settlement role"),
            ("unearned_revenue_account_id", "Unearned revenue", "liability", "Settlement role"),
            ("prepaid_expenses_account_id", "Prepaid expenses", "asset", "Settlement role"),
            (
                "unallocated_debits_account_id",
                "Unallocated debits (default debit side)",
                "suspense",
                "Settlement role",
            ),
            (
                "unallocated_credits_account_id",
                "Unallocated credits (default credit side)",
                "suspense",
                "Settlement role",
            ),
        ]

        account_ids: set[int] = set()
        type_checks: list[tuple[str, str, int, str]] = []
        active_checks: list[tuple[str, str, int]] = []

        for field, label, expected_type, setting_kind in type_rules:
            account_id = getattr(payload, field)
            if account_id is None:
                continue
            account_ids.add(account_id)
            type_checks.append((setting_kind, label, account_id, expected_type))
            if account_id != existing.get(field):
                active_checks.append((setting_kind, label, account_id))

        cheque_checks: list[tuple[str, int, str]] = []
        cash_checks: list[tuple[str, int]] = []
        new_cr = payload.default_cheque_credit_account_id
        if new_cr is not None and new_cr != existing.get("default_cheque_credit_account_id"):
            account_ids.add(new_cr)
            cheque_checks.append(("Default cheque credit account", new_cr, "credit"))
        new_dr = payload.default_cheque_debit_account_id
        if new_dr is not None and new_dr != existing.get("default_cheque_debit_account_id"):
            account_ids.add(new_dr)
            cheque_checks.append(("Default cheque debit account", new_dr, "debit"))

        cash_label = "Default cash account"
        new_cash = payload.default_cash_account_id
        if (
            "default_cash_account_id" in fields_set
            and new_cash is not None
            and new_cash != existing.get("default_cash_account_id")
        ):
            account_ids.add(new_cash)
            cash_checks.append((cash_label, new_cash))

        if not account_ids:
            return

        cur.execute(
            "SELECT id, name, type, is_active FROM accounts WHERE id = ANY(%s)",
            (sorted(account_ids),),
        )
        accounts_by_id = {row["id"]: row for row in cur.fetchall()}

        errors: list[str] = []
        type_error_labels: set[str] = set()
        ledger_setting_kind = "Ledger setting"

        for setting_kind, label, account_id, expected_type in type_checks:
            row = accounts_by_id.get(account_id)
            if not row:
                errors.append(
                    LedgerService._ledger_setting_not_found_message(setting_kind, label, account_id)
                )
                continue
            if row["type"] != expected_type:
                type_error_labels.add(label)
                errors.append(
                    LedgerService._ledger_setting_type_mismatch_message(
                        setting_kind,
                        label,
                        expected_type,
                        row["name"],
                        account_id,
                        row["type"],
                    )
                )

        for setting_kind, label, account_id in active_checks:
            if label in type_error_labels:
                continue
            row = accounts_by_id.get(account_id)
            if row and not row["is_active"]:
                errors.append(
                    LedgerService._ledger_setting_inactive_message(
                        setting_kind,
                        label,
                        row["name"],
                        account_id,
                    )
                )

        for label, account_id, kind in cheque_checks:
            row = accounts_by_id.get(account_id)
            if not row:
                errors.append(
                    LedgerService._ledger_setting_not_found_message(
                        ledger_setting_kind,
                        label,
                        account_id,
                    )
                )
                continue
            if kind == "credit":
                if row["type"] != "asset":
                    errors.append(
                        LedgerService._ledger_setting_type_mismatch_message(
                            ledger_setting_kind,
                            label,
                            "asset",
                            row["name"],
                            account_id,
                            row["type"],
                        )
                    )
                elif not row["is_active"]:
                    errors.append(
                        LedgerService._ledger_setting_inactive_message(
                            ledger_setting_kind,
                            label,
                            row["name"],
                            account_id,
                        )
                    )
            elif row["type"] == "suspense":
                errors.append(
                    f'{ledger_setting_kind} "{label}" cannot use a suspense account. '
                    f'"{row["name"]}" ({account_id}) is a suspense account.'
                )
            elif not row["is_active"]:
                errors.append(
                    LedgerService._ledger_setting_inactive_message(
                        ledger_setting_kind,
                        label,
                        row["name"],
                        account_id,
                    )
                )

        for label, account_id in cash_checks:
            row = accounts_by_id.get(account_id)
            if not row:
                errors.append(
                    LedgerService._ledger_setting_not_found_message(
                        ledger_setting_kind,
                        label,
                        account_id,
                    )
                )
                continue
            if row["type"] not in ("asset", "liability"):
                errors.append(
                    LedgerService._ledger_setting_asset_or_liability_mismatch_message(
                        ledger_setting_kind,
                        label,
                        row["name"],
                        account_id,
                        row["type"],
                    )
                )
            elif not row["is_active"]:
                errors.append(
                    LedgerService._ledger_setting_inactive_message(
                        ledger_setting_kind,
                        label,
                        row["name"],
                        account_id,
                    )
                )

        if errors:
            raise LedgerSettingsValidationError(errors)

    @staticmethod
    def _fetch_settings_row(cur):
        cur.execute(
            """
            SELECT accounts_receivable_account_id, accounts_payable_account_id,
                   unearned_revenue_account_id, prepaid_expenses_account_id
            FROM ledger_settings
            WHERE id = 1
            """
        )
        row = cur.fetchone()
        if not row:
            raise LedgerValidationError("ledger settings row is missing")
        return row

    @staticmethod
    def _load_settlement_obligations(cur, party_id: int, allocations):
        obligation_ids = [item.obligation_id for item in allocations]
        cur.execute(
            """
            SELECT id, party_id, obligation_type, status, open_amount, source_entry_id, source_line_id
            FROM accrual_obligations
            WHERE id = ANY(%s)
            FOR UPDATE
            """,
            (obligation_ids,),
        )
        rows = cur.fetchall()
        if len(rows) != len(obligation_ids):
            raise LedgerValidationError("one or more obligations do not exist")
        by_id = {row["id"]: row for row in rows}
        ordered = [by_id[oid] for oid in obligation_ids]
        for row in ordered:
            if row["party_id"] != party_id:
                raise LedgerValidationError("all obligations must belong to the selected party")
            if row["status"] in {"settled", "reconciled"}:
                raise LedgerValidationError(
                    LedgerService._already_settled_obligation_message(cur, row),
                )
            if row["source_entry_id"] is None:
                row["source_entry_date"] = None
                row["source_entry_summary"] = None
                continue
            cur.execute(
                "SELECT entry_date, summary FROM journal_entries WHERE id = %s",
                (row["source_entry_id"],),
            )
            source = cur.fetchone()
            row["source_entry_date"] = source["entry_date"] if source else None
            row["source_entry_summary"] = (
                (source["summary"] or "").strip() or None if source else None
            )
        return ordered

    @staticmethod
    def _account_name_label(cur, account_id: int) -> str:
        cur.execute("SELECT name FROM accounts WHERE id = %s", (account_id,))
        row = cur.fetchone()
        if row:
            return f"account '{row['name']}' (id {account_id})"
        return f"account id {account_id}"

    @staticmethod
    def _party_name_label(cur, party_id: int) -> str:
        cur.execute("SELECT name FROM parties WHERE id = %s", (party_id,))
        row = cur.fetchone()
        if row:
            return f"party '{row['name']}' (id {party_id})"
        return f"party id {party_id}"

    @staticmethod
    def _already_settled_obligation_message(cur, row: dict) -> str:
        party_label = LedgerService._party_name_label(cur, int(row["party_id"]))
        return (
            f"cannot settle obligation {row['id']} for {party_label}: already {row['status']} "
            "(settled/reconciled obligations cannot be settled again)"
        )

    @staticmethod
    def _settlement_journal_summary(obligations, allocation_by_id: dict[int, Decimal]) -> str:
        """Earliest source accrual (by entry date, then id) among obligations with positive allocation."""
        candidates: list[tuple[date, int, str | None]] = []
        for row in obligations:
            if allocation_by_id[row["id"]] <= Decimal("0"):
                continue
            eid = row.get("source_entry_id")
            if eid is None:
                continue
            ed = row.get("source_entry_date")
            if ed is None:
                continue
            summ = row.get("source_entry_summary")
            candidates.append((ed, eid, (summ or "").strip() or None))
        if not candidates:
            return "Settlement"
        _ed, _eid, accrual_summary = min(candidates, key=lambda c: (c[0], c[1]))
        if not accrual_summary:
            return "Settlement"
        return f"Settlement {accrual_summary}"

    @staticmethod
    def _allocations_all_same_accrual_day(
        obligations, allocation_by_id: dict[int, Decimal], event_date: date
    ) -> bool:
        """True when every positively allocated obligation is tied to an accrual dated event_date."""
        saw_allocation = False
        for row in obligations:
            if allocation_by_id[row["id"]] <= Decimal("0"):
                continue
            saw_allocation = True
            if row.get("source_entry_id") is None or row.get("source_line_id") is None:
                return False
            sd = row.get("source_entry_date")
            if sd is None or sd != event_date:
                return False
        return saw_allocation

    @staticmethod
    def _same_day_settle_receivable_obligation(
        cur,
        obligation: dict,
        allocation_amount: Decimal,
        cash_account_id: int,
        ar_account_id: int,
    ) -> None:
        """Move allocated amount from A/R to cash on the accrual entry (same calendar day as settlement)."""
        source_line_id = obligation["source_line_id"]
        cur.execute(
            """
            SELECT entry_id, party_id, account_id, amount
            FROM journal_lines
            WHERE id = %s
            FOR UPDATE
            """,
            (source_line_id,),
        )
        line = cur.fetchone()
        if not line:
            raise LedgerValidationError("obligation source line not found for same-day settlement")
        if line["account_id"] != ar_account_id:
            raise LedgerValidationError(
                "same-day receipt settlement expects the obligation bridge on accounts receivable"
            )
        current = Decimal(line["amount"])
        sign = Decimal("1") if current >= Decimal("0") else Decimal("-1")
        allocated_signed = sign * allocation_amount
        remaining_signed = current - allocated_signed
        if remaining_signed == Decimal("0"):
            cur.execute(
                """
                UPDATE journal_lines
                SET account_id = %s
                WHERE id = %s
                """,
                (cash_account_id, source_line_id),
            )
            return
        cur.execute(
            """
            UPDATE journal_lines
            SET amount = %s
            WHERE id = %s
            """,
            (remaining_signed, source_line_id),
        )
        cur.execute(
            """
            INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
            VALUES (%s, %s, %s, %s)
            """,
            (line["entry_id"], cash_account_id, line["party_id"], allocated_signed),
        )

    @staticmethod
    def _same_day_settle_payable_obligation(
        cur,
        obligation: dict,
        allocation_amount: Decimal,
        cash_account_id: int,
        ap_account_id: int,
    ) -> None:
        """Move allocated amount from A/P to cash on the accrual entry (same calendar day as settlement)."""
        source_line_id = obligation["source_line_id"]
        cur.execute(
            """
            SELECT entry_id, party_id, account_id, amount
            FROM journal_lines
            WHERE id = %s
            FOR UPDATE
            """,
            (source_line_id,),
        )
        line = cur.fetchone()
        if not line:
            raise LedgerValidationError("obligation source line not found for same-day settlement")
        if line["account_id"] != ap_account_id:
            raise LedgerValidationError(
                "same-day payment settlement expects the obligation bridge on accounts payable"
            )
        current = Decimal(line["amount"])
        sign = Decimal("1") if current >= Decimal("0") else Decimal("-1")
        allocated_signed = sign * allocation_amount
        remaining_signed = current - allocated_signed
        if remaining_signed == Decimal("0"):
            cur.execute(
                """
                UPDATE journal_lines
                SET account_id = %s
                WHERE id = %s
                """,
                (cash_account_id, source_line_id),
            )
            return
        cur.execute(
            """
            UPDATE journal_lines
            SET amount = %s
            WHERE id = %s
            """,
            (remaining_signed, source_line_id),
        )
        cur.execute(
            """
            INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
            VALUES (%s, %s, %s, %s)
            """,
            (line["entry_id"], cash_account_id, line["party_id"], allocated_signed),
        )

    @staticmethod
    def _append_cash_and_unearned_lines(
        cur,
        entry_id: int,
        party_id: int,
        cash_account_id: int,
        unearned_account_id: int,
        unapplied: Decimal,
    ) -> None:
        cur.execute(
            """
            INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
            VALUES (%s, %s, %s, %s)
            """,
            (entry_id, cash_account_id, party_id, unapplied),
        )
        cur.execute(
            """
            INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
            VALUES (%s, %s, %s, %s)
            """,
            (entry_id, unearned_account_id, party_id, -unapplied),
        )

    @staticmethod
    def _append_cash_and_prepaid_lines(
        cur,
        entry_id: int,
        party_id: int,
        cash_account_id: int,
        prepaid_account_id: int,
        unapplied: Decimal,
    ) -> None:
        cur.execute(
            """
            INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
            VALUES (%s, %s, %s, %s)
            """,
            (entry_id, cash_account_id, party_id, -unapplied),
        )
        cur.execute(
            """
            INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
            VALUES (%s, %s, %s, %s)
            """,
            (entry_id, prepaid_account_id, party_id, unapplied),
        )

    @staticmethod
    def _validate_obligation_types_for_settlement(settlement_type: str, obligations) -> None:
        expected = "receivable" if settlement_type == "receipt" else "payable"
        for row in obligations:
            if row["obligation_type"] != expected:
                raise LedgerValidationError(f"{settlement_type} settlements require {expected} obligations")

    @staticmethod
    def _split_receipt_allocations(event_date: date, obligations, allocation_by_id) -> tuple[Decimal, Decimal]:
        due = Decimal("0")
        early = Decimal("0")
        for row in obligations:
            amount = allocation_by_id[row["id"]]
            source_date = row.get("source_entry_date")
            if source_date is not None and source_date > event_date:
                early += amount
            else:
                due += amount
        return due, early

    @staticmethod
    def _split_payment_allocations(event_date: date, obligations, allocation_by_id) -> tuple[Decimal, Decimal]:
        due = Decimal("0")
        early = Decimal("0")
        for row in obligations:
            amount = allocation_by_id[row["id"]]
            source_date = row.get("source_entry_date")
            if source_date is not None and source_date > event_date:
                early += amount
            else:
                due += amount
        return due, early

    @staticmethod
    def _validate_allocation_amounts(allocations, obligations) -> None:
        open_by_id = {row["id"]: Decimal(row["open_amount"]) for row in obligations}
        for item in allocations:
            if item.amount > open_by_id[item.obligation_id]:
                raise LedgerValidationError("allocation amount cannot exceed obligation open amount")

    @staticmethod
    def _settlement_lines_from_payload(payload: JournalEntryWrite) -> list[JournalLineIn]:
        return [line for line in payload.lines if line.obligation_id is not None]

    @staticmethod
    def _allocation_by_id_from_settlement_lines(payload: JournalEntryWrite) -> dict[int, Decimal]:
        allocation_by_id: dict[int, Decimal] = {}
        for line in LedgerService._settlement_lines_from_payload(payload):
            assert line.obligation_id is not None
            alloc = abs(line.amount)
            if alloc <= Decimal("0"):
                raise LedgerValidationError("obligation settlement amount must be non-zero")
            if line.obligation_id in allocation_by_id:
                raise LedgerValidationError("duplicate obligation-id on journal entry lines")
            allocation_by_id[line.obligation_id] = alloc
        return allocation_by_id

    def _load_obligations_by_ids_for_settlement(self, cur, obligation_ids: list[int]) -> list[dict]:
        if not obligation_ids:
            return []
        cur.execute(
            """
            SELECT id, party_id, obligation_type, status, open_amount, source_entry_id, source_line_id
            FROM accrual_obligations
            WHERE id = ANY(%s)
            FOR UPDATE
            """,
            (obligation_ids,),
        )
        rows = cur.fetchall()
        by_id = {row["id"]: row for row in rows}
        if len(by_id) != len(obligation_ids):
            missing = next(oid for oid in obligation_ids if oid not in by_id)
            raise LedgerValidationError(f"obligation id {missing} does not exist")
        ordered = [by_id[oid] for oid in obligation_ids]
        for row in ordered:
            if row["status"] in {"settled", "reconciled"}:
                raise LedgerValidationError(
                    LedgerService._already_settled_obligation_message(cur, row),
                )
            if row["source_entry_id"] is None:
                row["source_entry_date"] = None
                row["source_entry_summary"] = None
                continue
            cur.execute(
                "SELECT entry_date, summary FROM journal_entries WHERE id = %s",
                (row["source_entry_id"],),
            )
            source = cur.fetchone()
            row["source_entry_date"] = source["entry_date"] if source else None
            row["source_entry_summary"] = (
                (source["summary"] or "").strip() or None if source else None
            )
        return ordered

    def _validate_journal_entry_settlement_lines(
        self,
        cur,
        payload: JournalEntryWrite,
        settings: dict,
    ) -> None:
        allocation_by_id = self._allocation_by_id_from_settlement_lines(payload)
        obligations = self._load_obligations_by_ids_for_settlement(cur, list(allocation_by_id.keys()))
        settlement_type = self._settlement_type_from_obligations(obligations)
        self._validate_obligation_types_for_settlement(settlement_type, obligations)
        open_by_id = {row["id"]: Decimal(row["open_amount"]) for row in obligations}
        for oid, alloc in allocation_by_id.items():
            if alloc > open_by_id[oid]:
                ob_row = next(r for r in obligations if r["id"] == oid)
                ob_party = self._party_name_label(cur, int(ob_row["party_id"]))
                raise LedgerValidationError(
                    f"allocation {alloc} for obligation {oid} ({ob_party}) "
                    f"exceeds open amount {open_by_id[oid]}"
                )
        self._validate_settlement_line_accounts(
            cur,
            payload,
            obligations,
            allocation_by_id,
            settlement_type,
            settings,
        )
        if settlement_type == "receipt":
            _, early_allocated = self._split_receipt_allocations(
                payload.entry_date,
                obligations,
                allocation_by_id,
            )
            if early_allocated > Decimal("0") and settings["unearned_revenue_account_id"] is None:
                raise LedgerValidationError("configure unearned revenue account for early receipts")
        else:
            _, early_allocated = self._split_payment_allocations(
                payload.entry_date,
                obligations,
                allocation_by_id,
            )
            if early_allocated > Decimal("0") and settings["prepaid_expenses_account_id"] is None:
                raise LedgerValidationError("configure prepaid expenses account for early payments")

    @staticmethod
    def _validate_settlement_line_accounts(
        cur,
        payload: JournalEntryWrite,
        obligations: list[dict],
        allocation_by_id: dict[int, Decimal],
        settlement_type: str,
        settings: dict,
    ) -> None:
        ob_by_id = {int(row["id"]): row for row in obligations}
        if settlement_type == "receipt":
            ar_id = settings.get("accounts_receivable_account_id")
            ur_id = settings.get("unearned_revenue_account_id")
            if ar_id is None:
                raise LedgerValidationError("configure accounts receivable account in ledger settings first")
            for line in LedgerService._settlement_lines_from_payload(payload):
                assert line.obligation_id is not None
                ob = ob_by_id[line.obligation_id]
                ob_party = LedgerService._party_name_label(cur, int(ob["party_id"]))
                bridge_id = receipt_bridge_account_id(
                    payload.entry_date,
                    ob.get("source_entry_date"),
                    accounts_receivable_account_id=ar_id,
                    unearned_revenue_account_id=ur_id,
                )
                if bridge_id is None:
                    raise LedgerValidationError("configure unearned revenue account for early receipts")
                bridge_label = LedgerService._account_name_label(cur, int(bridge_id))
                if line.account_id != int(bridge_id):
                    line_account = LedgerService._account_name_label(cur, line.account_id)
                    raise LedgerValidationError(
                        f"receipt settlement for obligation {line.obligation_id} ({ob_party}) "
                        f"must use {bridge_label}, not {line_account}"
                    )
                if line.amount >= Decimal("0"):
                    raise LedgerValidationError(
                        f"receipt settlement for obligation {line.obligation_id} ({ob_party}) "
                        f"on {bridge_label} must be negative, got {line.amount}"
                    )
                if line.party_id is not None and line.party_id != int(ob["party_id"]):
                    line_party = LedgerService._party_name_label(cur, line.party_id)
                    raise LedgerValidationError(
                        f"obligation {line.obligation_id} line party {line_party} "
                        f"does not match obligation party {ob_party}"
                    )
                if abs(line.amount) != allocation_by_id[line.obligation_id]:
                    raise LedgerValidationError(
                        f"obligation {line.obligation_id} ({ob_party}) line amount {abs(line.amount)} "
                        f"must equal settlement amount {allocation_by_id[line.obligation_id]}"
                    )
        else:
            ap_id = settings.get("accounts_payable_account_id")
            prepaid_id = settings.get("prepaid_expenses_account_id")
            if ap_id is None:
                raise LedgerValidationError("configure accounts payable account in ledger settings first")
            for line in LedgerService._settlement_lines_from_payload(payload):
                assert line.obligation_id is not None
                ob = ob_by_id[line.obligation_id]
                ob_party = LedgerService._party_name_label(cur, int(ob["party_id"]))
                bridge_id = payment_bridge_account_id(
                    payload.entry_date,
                    ob.get("source_entry_date"),
                    accounts_payable_account_id=ap_id,
                    prepaid_expenses_account_id=prepaid_id,
                )
                if bridge_id is None:
                    raise LedgerValidationError("configure prepaid expenses account for early payments")
                bridge_label = LedgerService._account_name_label(cur, int(bridge_id))
                if line.account_id != int(bridge_id):
                    line_account = LedgerService._account_name_label(cur, line.account_id)
                    raise LedgerValidationError(
                        f"payment settlement for obligation {line.obligation_id} ({ob_party}) "
                        f"must use {bridge_label}, not {line_account}"
                    )
                if line.amount <= Decimal("0"):
                    raise LedgerValidationError(
                        f"payment settlement for obligation {line.obligation_id} ({ob_party}) "
                        f"on {bridge_label} must be positive, got {line.amount}"
                    )
                if line.party_id is not None and line.party_id != int(ob["party_id"]):
                    line_party = LedgerService._party_name_label(cur, line.party_id)
                    raise LedgerValidationError(
                        f"obligation {line.obligation_id} line party {line_party} "
                        f"does not match obligation party {ob_party}"
                    )
                if abs(line.amount) != allocation_by_id[line.obligation_id]:
                    raise LedgerValidationError(
                        f"obligation {line.obligation_id} ({ob_party}) line amount {abs(line.amount)} "
                        f"must equal settlement amount {allocation_by_id[line.obligation_id]}"
                    )

    @staticmethod
    def _eligible_for_same_day_receipt_collapse(
        payload: JournalEntryWrite,
        obligations: list[dict],
        allocation_by_id: dict[int, Decimal],
        settings: dict,
    ) -> bool:
        settlement_lines = LedgerService._settlement_lines_from_payload(payload)
        if len(settlement_lines) != 1:
            return False
        if len(payload.lines) != 2:
            return False
        if LedgerService._settlement_type_from_obligations(obligations) != "receipt":
            return False
        obligation = obligations[0]
        oid = int(obligation["id"])
        alloc_amt = allocation_by_id[oid]
        if alloc_amt != Decimal(obligation["open_amount"]):
            return False
        if obligation.get("source_entry_id") is None or obligation.get("source_line_id") is None:
            return False
        if obligation.get("source_entry_date") != payload.entry_date:
            return False
        ar_id = settings.get("accounts_receivable_account_id")
        if ar_id is None:
            return False
        bridge_line = settlement_lines[0]
        if bridge_line.account_id != int(ar_id):
            return False
        if bridge_line.amount >= Decimal("0"):
            return False
        party_id = int(obligation["party_id"])
        cash_lines = [
            line
            for line in payload.lines
            if line.obligation_id is None and line.amount > Decimal("0")
        ]
        if len(cash_lines) != 1:
            return False
        cash_line = cash_lines[0]
        if cash_line.amount != alloc_amt:
            return False
        if cash_line.party_id is not None and cash_line.party_id != party_id:
            return False
        if bridge_line.party_id is not None and bridge_line.party_id != party_id:
            return False
        return True

    @staticmethod
    def _eligible_for_same_day_payment_collapse(
        payload: JournalEntryWrite,
        obligations: list[dict],
        allocation_by_id: dict[int, Decimal],
        settings: dict,
    ) -> bool:
        settlement_lines = LedgerService._settlement_lines_from_payload(payload)
        if len(settlement_lines) != 1:
            return False
        if len(payload.lines) != 2:
            return False
        if LedgerService._settlement_type_from_obligations(obligations) != "payment":
            return False
        obligation = obligations[0]
        oid = int(obligation["id"])
        alloc_amt = allocation_by_id[oid]
        if alloc_amt != Decimal(obligation["open_amount"]):
            return False
        if obligation.get("source_entry_id") is None or obligation.get("source_line_id") is None:
            return False
        if obligation.get("source_entry_date") != payload.entry_date:
            return False
        ap_id = settings.get("accounts_payable_account_id")
        if ap_id is None:
            return False
        bridge_line = settlement_lines[0]
        if bridge_line.account_id != int(ap_id):
            return False
        if bridge_line.amount <= Decimal("0"):
            return False
        party_id = int(obligation["party_id"])
        cash_lines = [
            line
            for line in payload.lines
            if line.obligation_id is None and line.amount < Decimal("0")
        ]
        if len(cash_lines) != 1:
            return False
        cash_line = cash_lines[0]
        if cash_line.amount != -alloc_amt:
            return False
        if cash_line.party_id is not None and cash_line.party_id != party_id:
            return False
        if bridge_line.party_id is not None and bridge_line.party_id != party_id:
            return False
        return True

    def _insert_journal_entry_with_line_settlements(
        self,
        cur,
        payload: JournalEntryWrite,
        *,
        import_batch_id: int | None,
        settings: dict,
    ) -> int:
        """Insert a journal entry, applying obligation settlements from ``obligation_id`` lines (#151 / #220)."""
        settlement_lines = self._settlement_lines_from_payload(payload)
        if not settlement_lines:
            return self._insert_journal_entry_as_new(cur, payload, import_batch_id=import_batch_id)

        allocation_by_id = self._allocation_by_id_from_settlement_lines(payload)
        obligations = self._load_obligations_by_ids_for_settlement(cur, list(allocation_by_id.keys()))
        settlement_type = self._settlement_type_from_obligations(obligations)
        self._validate_obligation_types_for_settlement(settlement_type, obligations)
        open_by_id = {row["id"]: Decimal(row["open_amount"]) for row in obligations}
        for oid, alloc in allocation_by_id.items():
            if alloc > open_by_id[oid]:
                ob_row = next(r for r in obligations if r["id"] == oid)
                ob_party = self._party_name_label(cur, int(ob_row["party_id"]))
                raise LedgerValidationError(
                    f"allocation {alloc} for obligation {oid} ({ob_party}) "
                    f"exceeds open amount {open_by_id[oid]}"
                )
        self._validate_settlement_line_accounts(
            cur,
            payload,
            obligations,
            allocation_by_id,
            settlement_type,
            settings,
        )

        collapse_same_day = self._eligible_for_same_day_receipt_collapse(
            payload,
            obligations,
            allocation_by_id,
            settings,
        )
        if not collapse_same_day:
            collapse_same_day = self._eligible_for_same_day_payment_collapse(
                payload,
                obligations,
                allocation_by_id,
                settings,
            )

        if collapse_same_day:
            obligation = obligations[0]
            alloc_amt = allocation_by_id[int(obligation["id"])]
            if settlement_type == "receipt":
                bridge_id = settings["accounts_receivable_account_id"]
                cash_line = next(
                    line for line in payload.lines if line.obligation_id is None and line.amount > Decimal("0")
                )
                self._same_day_settle_receivable_obligation(
                    cur,
                    obligation,
                    alloc_amt,
                    cash_line.account_id,
                    int(bridge_id),
                )
            else:
                bridge_id = settings["accounts_payable_account_id"]
                cash_line = next(
                    line for line in payload.lines if line.obligation_id is None and line.amount < Decimal("0")
                )
                self._same_day_settle_payable_obligation(
                    cur,
                    obligation,
                    alloc_amt,
                    cash_line.account_id,
                    int(bridge_id),
                )
            entry_id = int(obligation["source_entry_id"])
            if import_batch_id is not None:
                cur.execute(
                    """
                    UPDATE journal_entries
                    SET import_batch_id = %s, updated_at = NOW()
                    WHERE id = %s
                    """,
                    (import_batch_id, entry_id),
                )
        else:
            entry_id = self._insert_journal_entry_as_new(
                cur, payload, import_batch_id=import_batch_id
            )
            if settlement_type == "receipt":
                _, early_allocated = self._split_receipt_allocations(
                    payload.entry_date,
                    obligations,
                    allocation_by_id,
                )
                if early_allocated > Decimal("0") and settings["unearned_revenue_account_id"] is None:
                    raise LedgerValidationError("configure unearned revenue account for early receipts")
            elif settlement_type == "payment":
                _, early_allocated = self._split_payment_allocations(
                    payload.entry_date,
                    obligations,
                    allocation_by_id,
                )
                if early_allocated > Decimal("0") and settings["prepaid_expenses_account_id"] is None:
                    raise LedgerValidationError("configure prepaid expenses account for early payments")

        cash_line = next(
            line
            for line in payload.lines
            if line.obligation_id is None
            and (
                (settlement_type == "receipt" and line.amount > Decimal("0"))
                or (settlement_type == "payment" and line.amount < Decimal("0"))
            )
        )
        self._insert_settlement_allocations_and_update_obligations(
            cur,
            entry_id,
            obligations,
            allocation_by_id,
            journal_payload=None if collapse_same_day else payload,
            collapse_same_day=collapse_same_day,
            cash_account_id=int(cash_line.account_id),
        )
        self._relink_accrual_attachments_to_settlement_entry(
            cur,
            entry_id,
            obligations,
            allocation_by_id,
        )
        self._apply_early_settlement_reclassifications(
            cur,
            settlement_type=settlement_type,
            collapse_same_day=collapse_same_day,
            event_date=payload.entry_date,
            obligations=obligations,
            allocation_by_id=allocation_by_id,
            settings=settings,
        )
        self._assert_entry_balanced(cur, entry_id)
        return entry_id

    def _insert_import_batch_entry(
        self,
        cur,
        payload: JournalEntryWrite,
        *,
        batch_id: int,
        settings: dict,
    ) -> int:
        return self._insert_journal_entry_with_line_settlements(
            cur,
            payload,
            import_batch_id=batch_id,
            settings=settings,
        )

    @staticmethod
    def _relink_accrual_attachments_to_settlement_entry(
        cur,
        settlement_entry_id: int,
        obligations: list[dict],
        allocation_by_id: dict[int, Decimal],
    ) -> None:
        """Copy attachment links from accrual JEs onto the settlement JE (#260 / US-3)."""
        source_entry_ids = [
            int(obligation["source_entry_id"])
            for obligation in obligations
            if allocation_by_id.get(obligation["id"], Decimal("0")) > Decimal("0")
            and obligation.get("source_entry_id") is not None
        ]
        if not source_entry_ids:
            return
        cur.execute(
            """
            INSERT INTO journal_entry_attachments (journal_entry_id, attachment_id)
            SELECT DISTINCT %s, j.attachment_id
            FROM journal_entry_attachments j
            WHERE j.journal_entry_id = ANY(%s)
              AND j.journal_entry_id <> %s
            ON CONFLICT (journal_entry_id, attachment_id) DO NOTHING
            """,
            (settlement_entry_id, source_entry_ids, settlement_entry_id),
        )

    @staticmethod
    def _link_settlement_allocation_to_bridge_line(
        cur,
        allocation_id: int,
        line_id: int,
    ) -> None:
        cur.execute(
            """
            UPDATE journal_lines
            SET settlement_allocation_id = %s
            WHERE id = %s
              AND settlement_allocation_id IS NULL
            """,
            (allocation_id, line_id),
        )
        if cur.rowcount != 1:
            raise LedgerValidationError(
                f"could not link settlement allocation {allocation_id} to journal line {line_id}"
            )

    @staticmethod
    def _bridge_line_id_from_journal_payload(
        cur,
        entry_id: int,
        payload: JournalEntryWrite,
        obligation_id: int,
    ) -> int:
        for line in payload.lines:
            if line.obligation_id != obligation_id:
                continue
            cur.execute(
                """
                SELECT id
                FROM journal_lines
                WHERE entry_id = %s
                  AND account_id = %s
                  AND party_id IS NOT DISTINCT FROM %s
                  AND amount = %s
                  AND settlement_allocation_id IS NULL
                ORDER BY id ASC
                LIMIT 1
                """,
                (entry_id, line.account_id, line.party_id, line.amount),
            )
            row = cur.fetchone()
            if row:
                return int(row["id"])
        raise LedgerValidationError(
            f"settlement bridge line for obligation {obligation_id} not found on entry {entry_id}"
        )

    @staticmethod
    def _bridge_line_id_for_collapsed_allocation(
        cur,
        entry_id: int,
        obligation: dict,
        alloc_amt: Decimal,
        cash_account_id: int,
    ) -> int:
        source_line_id = obligation.get("source_line_id")
        if source_line_id is not None:
            cur.execute(
                """
                SELECT id, account_id, amount
                FROM journal_lines
                WHERE id = %s
                  AND entry_id = %s
                  AND settlement_allocation_id IS NULL
                """,
                (source_line_id, entry_id),
            )
            source = cur.fetchone()
            if source and int(source["account_id"]) == cash_account_id:
                if abs(Decimal(source["amount"])) == alloc_amt:
                    return int(source["id"])
        cur.execute(
            """
            SELECT id
            FROM journal_lines
            WHERE entry_id = %s
              AND party_id = %s
              AND account_id = %s
              AND ABS(amount) = %s
              AND settlement_allocation_id IS NULL
            ORDER BY id DESC
            LIMIT 1
            """,
            (entry_id, obligation["party_id"], cash_account_id, alloc_amt),
        )
        row = cur.fetchone()
        if row:
            return int(row["id"])
        if source_line_id is not None:
            return int(source_line_id)
        raise LedgerValidationError(
            f"collapsed settlement bridge line for obligation {obligation['id']} "
            f"not found on entry {entry_id}"
        )

    @staticmethod
    def _insert_settlement_allocations_and_update_obligations(
        cur,
        entry_id: int,
        obligations: list[dict],
        allocation_by_id: dict[int, Decimal],
        *,
        obligation_line_ids: dict[int, int] | None = None,
        journal_payload: JournalEntryWrite | None = None,
        collapse_same_day: bool = False,
        cash_account_id: int | None = None,
    ) -> list[int]:
        allocation_ids: list[int] = []
        for obligation in obligations:
            alloc_amt = allocation_by_id[obligation["id"]]
            if alloc_amt <= Decimal("0"):
                continue
            cur.execute(
                """
                INSERT INTO settlement_allocations (entry_id, obligation_id, amount)
                VALUES (%s, %s, %s)
                RETURNING id
                """,
                (entry_id, obligation["id"], alloc_amt),
            )
            allocation_id = int(cur.fetchone()["id"])
            allocation_ids.append(allocation_id)

            if obligation_line_ids and obligation["id"] in obligation_line_ids:
                line_id = obligation_line_ids[obligation["id"]]
            elif collapse_same_day:
                if cash_account_id is None:
                    raise LedgerValidationError(
                        "cash account is required to link collapsed settlement allocations"
                    )
                line_id = LedgerService._bridge_line_id_for_collapsed_allocation(
                    cur,
                    entry_id,
                    obligation,
                    alloc_amt,
                    cash_account_id,
                )
            elif journal_payload is not None:
                line_id = LedgerService._bridge_line_id_from_journal_payload(
                    cur,
                    entry_id,
                    journal_payload,
                    int(obligation["id"]),
                )
            else:
                raise LedgerValidationError(
                    f"no bridge line mapping for obligation {obligation['id']} on entry {entry_id}"
                )
            LedgerService._link_settlement_allocation_to_bridge_line(
                cur,
                allocation_id,
                line_id,
            )

            open_after = Decimal(obligation["open_amount"]) - alloc_amt
            new_status = "settled" if open_after == Decimal("0") else "partially_settled"
            cur.execute(
                """
                UPDATE accrual_obligations
                SET open_amount = %s, status = %s, updated_at = NOW()
                WHERE id = %s
                """,
                (open_after, new_status, obligation["id"]),
            )
            obligation["open_amount"] = open_after
        return allocation_ids

    @staticmethod
    def _apply_early_settlement_reclassifications(
        cur,
        *,
        settlement_type: str,
        collapse_same_day: bool,
        event_date: date,
        obligations: list[dict],
        allocation_by_id: dict[int, Decimal],
        settings: dict,
    ) -> None:
        if collapse_same_day:
            return
        if settlement_type == "receipt":
            for obligation in obligations:
                alloc_amt = allocation_by_id[obligation["id"]]
                if (
                    obligation.get("source_entry_date") is not None
                    and obligation["source_entry_date"] > event_date
                    and alloc_amt > Decimal("0")
                ):
                    if obligation.get("source_line_id") is None:
                        raise LedgerValidationError(
                            "future receivable obligation is missing source line for unearned reclassification"
                        )
                    LedgerService._reclassify_receivable_line_to_unearned(
                        cur,
                        obligation_id=obligation["id"],
                        source_line_id=obligation["source_line_id"],
                        ar_account_id=settings["accounts_receivable_account_id"],
                        unearned_account_id=settings["unearned_revenue_account_id"],
                        allocation_amount=alloc_amt,
                    )
            return
        if settlement_type != "payment":
            return
        for obligation in obligations:
            alloc_amt = allocation_by_id[obligation["id"]]
            if (
                obligation.get("source_entry_date") is not None
                and obligation["source_entry_date"] > event_date
                and alloc_amt > Decimal("0")
            ):
                if obligation.get("source_line_id") is None:
                    raise LedgerValidationError(
                        "future payable obligation is missing source line for prepaid reclassification"
                    )
                LedgerService._reclassify_payable_line_to_prepaid(
                    cur,
                    obligation_id=obligation["id"],
                    source_line_id=obligation["source_line_id"],
                    ap_account_id=settings["accounts_payable_account_id"],
                    prepaid_account_id=settings["prepaid_expenses_account_id"],
                    allocation_amount=alloc_amt,
                )

    def _insert_settlement_journal_lines(
        self,
        cur,
        payload: SettlementWrite,
        settings,
        entry_id: int,
        allocated_total: Decimal,
        obligations: list[dict],
        allocation_by_id: dict[int, Decimal],
        *,
        due_allocated: Decimal = Decimal("0"),
        early_allocated: Decimal = Decimal("0"),
    ) -> dict[int, int]:
        """Insert cash and per-obligation bridge lines; return obligation_id → line id."""
        del due_allocated, early_allocated
        obligation_line_ids: dict[int, int] = {}
        self._assert_account_active(cur, payload.cash_account_id)

        if payload.settlement_type == "receipt":
            cur.execute(
                """
                INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
                VALUES (%s, %s, %s, %s)
                """,
                (entry_id, payload.cash_account_id, payload.party_id, payload.amount),
            )
            for obligation in obligations:
                alloc = allocation_by_id.get(obligation["id"], Decimal("0"))
                if alloc <= Decimal("0"):
                    continue
                bridge_id = receipt_bridge_account_id(
                    payload.event_date,
                    obligation.get("source_entry_date"),
                    accounts_receivable_account_id=settings["accounts_receivable_account_id"],
                    unearned_revenue_account_id=settings["unearned_revenue_account_id"],
                )
                if bridge_id is None:
                    if is_early_receipt_obligation(
                        payload.event_date,
                        obligation.get("source_entry_date"),
                    ):
                        raise LedgerValidationError(
                            "configure unearned revenue account for early/over receipts"
                        )
                    raise LedgerValidationError(
                        "configure accounts receivable account in ledger settings first"
                    )
                self._assert_account_active(cur, bridge_id)
                cur.execute(
                    """
                    INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
                    VALUES (%s, %s, %s, %s)
                    RETURNING id
                    """,
                    (entry_id, bridge_id, payload.party_id, -alloc),
                )
                obligation_line_ids[int(obligation["id"])] = int(cur.fetchone()["id"])
            unapplied = payload.amount - allocated_total
            if unapplied > Decimal("0"):
                ur_account_id = settings["unearned_revenue_account_id"]
                self._assert_account_active(cur, ur_account_id)
                cur.execute(
                    """
                    INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (entry_id, ur_account_id, payload.party_id, -unapplied),
                )
        else:
            cur.execute(
                """
                INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
                VALUES (%s, %s, %s, %s)
                """,
                (entry_id, payload.cash_account_id, payload.party_id, -payload.amount),
            )
            for obligation in obligations:
                alloc = allocation_by_id.get(obligation["id"], Decimal("0"))
                if alloc <= Decimal("0"):
                    continue
                bridge_id = payment_bridge_account_id(
                    payload.event_date,
                    obligation.get("source_entry_date"),
                    accounts_payable_account_id=settings["accounts_payable_account_id"],
                    prepaid_expenses_account_id=settings["prepaid_expenses_account_id"],
                )
                if bridge_id is None:
                    if is_early_payment_obligation(
                        payload.event_date,
                        obligation.get("source_entry_date"),
                    ):
                        raise LedgerValidationError(
                            "configure prepaid expenses account for early/over payments"
                        )
                    raise LedgerValidationError(
                        "configure accounts payable account in ledger settings first"
                    )
                self._assert_account_active(cur, bridge_id)
                cur.execute(
                    """
                    INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
                    VALUES (%s, %s, %s, %s)
                    RETURNING id
                    """,
                    (entry_id, bridge_id, payload.party_id, alloc),
                )
                obligation_line_ids[int(obligation["id"])] = int(cur.fetchone()["id"])
            unapplied = payload.amount - allocated_total
            if unapplied > Decimal("0"):
                prepaid_account_id = settings["prepaid_expenses_account_id"]
                self._assert_account_active(cur, prepaid_account_id)
                cur.execute(
                    """
                    INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (entry_id, prepaid_account_id, payload.party_id, unapplied),
                )
        return obligation_line_ids

    @staticmethod
    def _reclassify_receivable_line_to_unearned(
        cur,
        obligation_id: int,
        source_line_id: int,
        ar_account_id: int,
        unearned_account_id: int,
        allocation_amount: Decimal,
    ) -> None:
        cur.execute(
            """
            SELECT entry_id, party_id, amount
            FROM journal_lines
            WHERE id = %s
            FOR UPDATE
            """,
            (source_line_id,),
        )
        source_line = cur.fetchone()
        if not source_line:
            raise LedgerValidationError("obligation source line not found for early receipt reclassification")
        current_amount = Decimal(source_line["amount"])
        sign = Decimal("1") if current_amount >= Decimal("0") else Decimal("-1")
        moved_amount = sign * allocation_amount
        remaining_amount = current_amount - moved_amount
        if remaining_amount == Decimal("0"):
            cur.execute(
                """
                UPDATE journal_lines
                SET account_id = %s
                WHERE id = %s
                """,
                (unearned_account_id, source_line_id),
            )
            return
        cur.execute(
            """
            UPDATE journal_lines
            SET account_id = %s, amount = %s
            WHERE id = %s
            """,
            (unearned_account_id, moved_amount, source_line_id),
        )
        cur.execute(
            """
            INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (
                source_line["entry_id"],
                ar_account_id,
                source_line["party_id"],
                remaining_amount,
            ),
        )
        new_ar_line_id = cur.fetchone()["id"]
        cur.execute(
            """
            UPDATE accrual_obligations
            SET source_line_id = %s, updated_at = NOW()
            WHERE id = %s
            """,
            (new_ar_line_id, obligation_id),
        )

    @staticmethod
    def _reclassify_payable_line_to_prepaid(
        cur,
        obligation_id: int,
        source_line_id: int,
        ap_account_id: int,
        prepaid_account_id: int,
        allocation_amount: Decimal,
    ) -> None:
        cur.execute(
            """
            SELECT entry_id, party_id, amount
            FROM journal_lines
            WHERE id = %s
            FOR UPDATE
            """,
            (source_line_id,),
        )
        source_line = cur.fetchone()
        if not source_line:
            raise LedgerValidationError("obligation source line not found for early payment reclassification")
        current_amount = Decimal(source_line["amount"])
        sign = Decimal("1") if current_amount >= Decimal("0") else Decimal("-1")
        moved_amount = sign * allocation_amount
        remaining_amount = current_amount - moved_amount
        if remaining_amount == Decimal("0"):
            cur.execute(
                """
                UPDATE journal_lines
                SET account_id = %s
                WHERE id = %s
                """,
                (prepaid_account_id, source_line_id),
            )
            return
        cur.execute(
            """
            UPDATE journal_lines
            SET account_id = %s, amount = %s
            WHERE id = %s
            """,
            (prepaid_account_id, moved_amount, source_line_id),
        )
        cur.execute(
            """
            INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (
                source_line["entry_id"],
                ap_account_id,
                source_line["party_id"],
                remaining_amount,
            ),
        )
        new_ap_line_id = cur.fetchone()["id"]
        cur.execute(
            """
            UPDATE accrual_obligations
            SET source_line_id = %s, updated_at = NOW()
            WHERE id = %s
            """,
            (new_ap_line_id, obligation_id),
        )

    def _build_frequency_dates(self, payload: AccrualPlanCreate) -> list[date]:
        if payload.frequency == "monthly_day":
            return generate_schedule(
                payload.start_date,
                increment=DateIncrement("months", 1),
                day_of_month=payload.day_of_month,
                end=payload.end_date,
                business_day_adjust=payload.business_day_adjust,
            )

        out: list[date] = []
        current = payload.start_date
        while current <= payload.end_date:
            candidate: date | None = None
            if payload.frequency == "weekly":
                delta = (payload.day_of_week - current.weekday()) % 7  # type: ignore[operator]
                candidate = current + timedelta(days=delta)
            elif payload.frequency == "yearly":
                candidate = safe_day(
                    current.year,
                    payload.month_of_year,  # type: ignore[arg-type]
                    payload.day_of_month,  # type: ignore[arg-type]
                )

            if candidate and payload.business_day_adjust and payload.frequency == "yearly":
                candidate = roll_forward_weekend(candidate)

            if candidate and payload.start_date <= candidate <= payload.end_date and candidate not in out:
                out.append(candidate)

            if payload.frequency == "weekly":
                current += timedelta(days=7)
            elif current.month == 12:
                current = date(current.year + 1, 1, 1)
            else:
                current = date(current.year, current.month + 1, 1)

        out.sort()
        return out

    @staticmethod
    def _render_template(template: str, entry_date: date, plan_name: str) -> str:
        return (
            template.replace("{date}", entry_date.isoformat())
            .replace("{month}", entry_date.strftime("%Y-%m"))
            .replace("{plan}", plan_name.strip())
            .strip()
        )

    def _preview_item_from_payload(
        self, payload: AccrualPlanCreate, entry_date: date, bridge_account_id: int
    ) -> AccrualPreviewItem:
        amount = payload.amount
        if payload.direction == "revenue":
            lines = [
                {"account_id": bridge_account_id, "party_id": payload.party_id, "amount": amount},
                {"account_id": payload.target_account_id, "party_id": payload.party_id, "amount": -amount},
            ]
        else:
            lines = [
                {"account_id": payload.target_account_id, "party_id": payload.party_id, "amount": amount},
                {"account_id": bridge_account_id, "party_id": payload.party_id, "amount": -amount},
            ]

        description = None
        if payload.description_template is not None:
            description = self._render_template(payload.description_template, entry_date, payload.name)

        return AccrualPreviewItem(
            entry_date=entry_date,
            summary=self._render_template(payload.summary_template, entry_date, payload.name),
            description=description,
            lines=lines,
        )

    @staticmethod
    def _resolve_accrual_plan_bridge(cur, direction: AccrualDirection) -> int:
        settings = LedgerService._fetch_settings_row(cur)
        bridge_id = accrual_plan_bridge_account_id(
            direction,
            accounts_receivable_account_id=settings["accounts_receivable_account_id"],
            accounts_payable_account_id=settings["accounts_payable_account_id"],
        )
        if bridge_id is None:
            if direction == "revenue":
                raise LedgerValidationError(
                    "configure accounts receivable account in ledger settings first"
                )
            raise LedgerValidationError(
                "configure accounts payable account in ledger settings first"
            )
        return int(bridge_id)

    @staticmethod
    def _assert_all_plan_references_exist(cur, payload: AccrualPlanCreate) -> None:
        cur.execute("SELECT id FROM parties WHERE id = %s", (payload.party_id,))
        if not cur.fetchone():
            raise LedgerValidationError("plan references unknown party")
        cur.execute(
            "SELECT id FROM accounts WHERE id = %s",
            (payload.target_account_id,),
        )
        if not cur.fetchone():
            raise LedgerValidationError("plan references unknown account")

    @staticmethod
    def _assert_plan_target_account_rules(cur, payload: AccrualPlanCreate) -> None:
        cur.execute(
            "SELECT type FROM accounts WHERE id = %s",
            (payload.target_account_id,),
        )
        row = cur.fetchone()
        if not row:
            raise LedgerValidationError("plan references unknown account")
        target_type = row["type"]
        if payload.direction == "revenue":
            if target_type != "revenue":
                raise LedgerValidationError("revenue plan target account must be type revenue")
        elif target_type != "expense":
            raise LedgerValidationError("expense plan target account must be type expense")

    def _assert_accrual_plan_write_valid(
        self, cur, payload: AccrualPlanCreate, bridge_account_id: int
    ) -> None:
        self._assert_all_plan_references_exist(cur, payload)
        self._assert_plan_target_account_rules(cur, payload)
        self._assert_party_active(cur, payload.party_id)
        self._assert_account_active(cur, payload.target_account_id)
        self._assert_account_active(cur, bridge_account_id)

    @staticmethod
    def _accrual_plan_row_params(payload: AccrualPlanCreate) -> tuple[object, ...]:
        return (
            payload.name.strip(),
            payload.direction,
            payload.party_id,
            payload.target_account_id,
            payload.frequency,
            payload.start_date,
            payload.end_date,
            payload.amount,
            payload.summary_template.strip(),
            payload.description_template,
            payload.day_of_week,
            payload.day_of_month,
            payload.month_of_year,
            payload.business_day_adjust,
        )

    @staticmethod
    def _insert_accrual_plan_schedule(
        cur,
        plan_id: int,
        payload: AccrualPlanCreate,
        preview: list[AccrualPreviewItem],
        bridge_account_id: int,
        *,
        obligation_due_date: date | None = None,
    ) -> None:
        for item in preview:
            cur.execute(
                """
                INSERT INTO journal_entries (entry_date, summary, description, accrual_plan_id)
                VALUES (%s, %s, %s, %s)
                RETURNING id
                """,
                (item.entry_date, item.summary, item.description, plan_id),
            )
            entry_id = cur.fetchone()["id"]
            bridge_line_id = None
            bridge_amount = Decimal("0")
            for line in item.lines:
                cur.execute(
                    """
                    INSERT INTO journal_lines (entry_id, account_id, party_id, amount)
                    VALUES (%s, %s, %s, %s)
                    RETURNING id
                    """,
                    (entry_id, line.account_id, line.party_id, line.amount),
                )
                line_id = cur.fetchone()["id"]
                if line.account_id == bridge_account_id:
                    bridge_line_id = line_id
                    bridge_amount = abs(Decimal(line.amount))
            if bridge_line_id is not None:
                obligation_type = "receivable" if payload.direction == "revenue" else "payable"
                cur.execute(
                    """
                    INSERT INTO accrual_obligations (
                        party_id, accrual_plan_id, source_entry_id, source_line_id,
                        obligation_type, status, original_amount, open_amount, due_date
                    )
                    VALUES (%s, %s, %s, %s, %s, 'open', %s, %s, %s)
                    """,
                    (
                        payload.party_id,
                        plan_id,
                        entry_id,
                        bridge_line_id,
                        obligation_type,
                        bridge_amount,
                        bridge_amount,
                        obligation_due_date,
                    ),
                )

    @staticmethod
    def _allocate_unique_accrual_plan_name(cur, base_name: str) -> str:
        cur.execute("SELECT 1 FROM accrual_plans WHERE name = %s", (base_name,))
        if not cur.fetchone():
            return base_name
        for suffix in range(2, 10_000):
            candidate = f"{base_name} ({suffix})"
            cur.execute("SELECT 1 FROM accrual_plans WHERE name = %s", (candidate,))
            if not cur.fetchone():
                return candidate
        raise LedgerValidationError(
            f'could not allocate a unique accrual plan name for "{base_name}"'
        )

    def scan_and_create_accrual_plan(
        self,
        payload: AccrualPlanScanCreate,
        *,
        scan_backend: ScanBackend | None = None,
    ) -> AccrualPlanScanResult:
        prepared = self._prepare_document_accrual(payload)
        jpeg_bytes = self.scan_flatbed_jpeg(scan_backend=scan_backend)
        return self._post_document_accrual(
            payload, prepared, document=jpeg_bytes, mime="image/jpeg", extension="jpg",
        )

    def create_accrual_plan_from_document(
        self,
        payload: AccrualPlanScanCreate,
        *,
        document: bytes,
        mime: str,
        extension: str,
    ) -> AccrualPlanScanResult:
        """Post a Bill from a supplied document: the scan-a-bill result without driving the scanner (#364)."""
        prepared = self._prepare_document_accrual(payload)
        return self._post_document_accrual(
            payload, prepared, document=document, mime=mime, extension=extension,
        )

    def _prepare_document_accrual(
        self, payload: AccrualPlanScanCreate,
    ) -> _PreparedDocumentAccrual:
        summary_clean = payload.summary.strip()
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    "SELECT name, is_active FROM parties WHERE id = %s",
                    (payload.party_id,),
                )
                party_row = cur.fetchone()
                if not party_row:
                    raise LedgerNotFoundError(f"party {payload.party_id} not found")
                if not party_row["is_active"]:
                    raise LedgerValidationError(
                        f'party "{party_row["name"]}" (id={payload.party_id}) is inactive'
                    )
                party_name = str(party_row["name"])

        plan_payload = AccrualPlanCreate(
            name=build_accrual_scan_plan_name(
                entry_date=payload.bill_date,
                party_name=party_name,
                summary=summary_clean,
            ),
            direction=payload.direction,
            party_id=payload.party_id,
            target_account_id=payload.target_account_id,
            frequency="monthly_day",
            start_date=payload.bill_date,
            end_date=payload.bill_date,
            amount=payload.amount,
            summary_template=summary_clean,
            description_template=None,
            day_of_month=payload.bill_date.day,
            business_day_adjust=False,
        )
        preview = self.preview_accrual_plan(plan_payload)
        if len(preview) != 1:
            raise LedgerValidationError(
                f"scan accrual for party \"{party_name}\" (id={payload.party_id}) "
                f"bill_date={payload.bill_date} produced {len(preview)} entries; expected 1"
            )
        if preview[0].entry_date != payload.bill_date:
            raise LedgerValidationError(
                f"scan accrual for party \"{party_name}\" (id={payload.party_id}) "
                f"bill_date={payload.bill_date} scheduled entry_date={preview[0].entry_date}"
            )

        return _PreparedDocumentAccrual(party_name, summary_clean, plan_payload, preview)

    def _post_document_accrual(
        self,
        payload: AccrualPlanScanCreate,
        prepared: _PreparedDocumentAccrual,
        *,
        document: bytes,
        mime: str,
        extension: str,
    ) -> AccrualPlanScanResult:
        party_name, summary_clean = prepared.party_name, prepared.summary_clean
        plan_payload, preview = prepared.plan_payload, prepared.preview
        filename = build_accrual_scan_filename(
            entry_date=payload.bill_date,
            party_name=party_name,
            summary=summary_clean,
            extension=extension,
        )
        ext_ref = payload.external_reference.strip() if payload.external_reference else None
        if ext_ref == "":
            ext_ref = None

        try:
            with self._connection_factory() as conn:
                with conn.transaction():
                    with conn.cursor(row_factory=dict_row) as cur:
                        bridge_id = self._resolve_accrual_plan_bridge(cur, plan_payload.direction)
                        self._assert_accrual_plan_write_valid(cur, plan_payload, bridge_id)
                        plan_name = self._allocate_unique_accrual_plan_name(cur, plan_payload.name)
                        plan_params = self._accrual_plan_row_params(plan_payload)
                        plan_params = (plan_name,) + plan_params[1:]
                        cur.execute(
                            f"""
                            INSERT INTO accrual_plans (
                                name, direction, party_id, target_account_id,
                                frequency, start_date, end_date, amount, summary_template, description_template,
                                day_of_week, day_of_month, month_of_year, business_day_adjust
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                            RETURNING id, name, direction, party_id, target_account_id,
                                      frequency, start_date, end_date, amount, summary_template, description_template,
                                      day_of_week, day_of_month, month_of_year, business_day_adjust,
                                      {audit_columns_sql()}
                            """,
                            plan_params,
                        )
                        plan_row = cur.fetchone()
                        plan_id = int(plan_row["id"])
                        self._insert_accrual_plan_schedule(
                            cur,
                            plan_id,
                            plan_payload,
                            preview,
                            bridge_id,
                            obligation_due_date=payload.due_date,
                        )
                        self._post_loan_interest(conn, self._accrual_plan_line_days(cur, plan_id))
                        cur.execute(
                            """
                            SELECT je.id AS entry_id
                            FROM journal_entries je
                            WHERE je.accrual_plan_id = %s
                            ORDER BY je.id ASC
                            LIMIT 1
                            """,
                            (plan_id,),
                        )
                        entry_row = cur.fetchone()
                        if not entry_row:
                            raise LedgerValidationError(
                                f'accrual plan "{plan_name}" (id={plan_id}) has no journal entries after scan create'
                            )
                        entry_id = int(entry_row["entry_id"])
                        cur.execute(
                            """
                            SELECT ao.id, ao.party_id, ao.accrual_plan_id, ao.source_entry_id,
                                   je.entry_date AS source_entry_date,
                                   je.summary AS source_entry_summary,
                                   ao.source_line_id, ao.obligation_type, ao.status,
                                   ao.original_amount, ao.open_amount, ao.due_date,
                                   ao.created_by, ao.created_via, ao.created_at, ao.updated_by, ao.updated_via, ao.updated_at
                            FROM accrual_obligations ao
                            LEFT JOIN journal_entries je ON je.id = ao.source_entry_id
                            WHERE ao.accrual_plan_id = %s
                            ORDER BY ao.id ASC
                            LIMIT 1
                            """,
                            (plan_id,),
                        )
                        obligation_row = cur.fetchone()
                        if not obligation_row:
                            raise LedgerValidationError(
                                f'accrual plan "{plan_name}" (id={plan_id}) has no obligation after scan create'
                            )
                        attachment = self._insert_journal_entry_attachment_row(
                            cur,
                            entry_id=entry_id,
                            file_bytes=document,
                            summary_clean=summary_clean,
                            ext_ref=ext_ref,
                            mime=mime,
                            original_name=filename,
                        )
        except (errors.RaiseException, errors.ForeignKeyViolation) as exc:
            _reraise_ledger_journal_db_error(exc)

        return AccrualPlanScanResult(
            plan=AccrualPlanOut.model_validate(plan_row),
            obligation=AccrualObligationOut.model_validate(obligation_row),
            attachment=attachment,
            source_entry_id=entry_id,
        )

    @staticmethod
    def _assert_accrual_plan_has_no_settlement_allocations(
        cur, plan_id: int, plan_name: str
    ) -> None:
        cur.execute(
            """
            SELECT COUNT(sa.id) AS allocation_count,
                   COUNT(DISTINCT ao.id) AS obligation_count
            FROM accrual_obligations ao
            INNER JOIN settlement_allocations sa ON sa.obligation_id = ao.id
            WHERE ao.accrual_plan_id = %s
            """,
            (plan_id,),
        )
        row = cur.fetchone()
        allocation_count = int(row["allocation_count"] or 0) if row else 0
        if allocation_count > 0:
            obligation_count = int(row["obligation_count"] or 0)
            raise LedgerConflictError(
                f'accrual plan "{plan_name}" (id={plan_id}) has {allocation_count} '
                f"settlement allocation(s) across {obligation_count} obligation(s) "
                "and cannot be edited"
            )

    def list_journal_entry_attachments(self, entry_id: int) -> list[JournalEntryAttachmentOut]:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute("SELECT id FROM journal_entries WHERE id = %s", (entry_id,))
                if not cur.fetchone():
                    raise LedgerNotFoundError(f"journal entry {entry_id} not found")
                cur.execute(
                    """
                    SELECT a.id, a.summary, a.external_reference, a.mime_type,
                           a.original_filename, a.created_by, a.created_via, a.created_at, a.updated_by, a.updated_via, a.updated_at
                    FROM attachments a
                    INNER JOIN journal_entry_attachments j ON j.attachment_id = a.id
                    WHERE j.journal_entry_id = %s
                    ORDER BY a.id ASC
                    """,
                    (entry_id,),
                )
                rows = cur.fetchall()
        return [JournalEntryAttachmentOut.model_validate(r) for r in rows]

    def add_journal_entry_attachment(
        self,
        entry_id: int,
        *,
        file_bytes: bytes,
        upload_filename: str | None,
        summary: str,
        external_reference: str | None,
    ) -> JournalEntryAttachmentOut:
        summary_clean = summary.strip()
        if not summary_clean:
            raise LedgerValidationError("attachment summary must not be blank")
        ext_ref: str | None
        if external_reference is not None and external_reference.strip():
            ext_ref = external_reference.strip()
        else:
            ext_ref = None
        original_name: str | None = None
        if upload_filename and upload_filename.strip():
            original_name = os.path.basename(upload_filename.strip()) or None
        if not file_bytes:
            raise LedgerValidationError("attachment file is empty")
        mime = detect_attachment_mime(file_bytes, original_name or upload_filename)

        with self._connection_factory() as conn:
            with conn.transaction():
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute(
                        "SELECT id FROM journal_entries WHERE id = %s",
                        (entry_id,),
                    )
                    if not cur.fetchone():
                        raise LedgerNotFoundError(f"journal entry {entry_id} not found")
                    return self._insert_journal_entry_attachment_row(
                        cur,
                        entry_id=entry_id,
                        file_bytes=file_bytes,
                        summary_clean=summary_clean,
                        ext_ref=ext_ref,
                        mime=mime,
                        original_name=original_name,
                    )

    def scan_flatbed_jpeg(self, scan_backend: ScanBackend | None = None) -> bytes:
        backend = scan_backend or get_scan_backend()
        settings = self._scan_settings()
        try:
            return backend.scan_flatbed(settings)
        except ScannerError as exc:
            raise ScannerIntegrationError(str(exc)) from exc

    def scan_and_attach_journal_entry(
        self,
        entry_id: int,
        *,
        summary: str,
        external_reference: str | None,
        scan_backend: ScanBackend | None = None,
    ) -> JournalEntryAttachmentOut:
        entry_date, party_name = self._journal_entry_scan_filename_context(entry_id)
        jpeg_bytes = self.scan_flatbed_jpeg(scan_backend=scan_backend)
        filename = build_journal_entry_scan_filename(
            entry_date=entry_date,
            summary=summary,
            party_name=party_name,
        )
        return self.add_journal_entry_attachment(
            entry_id,
            file_bytes=jpeg_bytes,
            upload_filename=filename,
            summary=summary,
            external_reference=external_reference,
        )

    def _scan_settings(self) -> ScanSettings:
        ledger = self.get_ledger_settings()
        app_settings = get_settings()
        return ScanSettings(
            device_uri=ledger.scanner_device_uri,
            dpi=ledger.scan_dpi,
            color_mode=ledger.scan_color_mode,
            env_device_uri=app_settings.scanner_device_uri,
        )

    def _journal_entry_scan_filename_context(self, entry_id: int) -> tuple[date, str | None]:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    "SELECT entry_date FROM journal_entries WHERE id = %s",
                    (entry_id,),
                )
                entry = cur.fetchone()
                if not entry:
                    raise LedgerNotFoundError(f"journal entry {entry_id} not found")
                cur.execute(
                    """
                    SELECT 1
                    FROM journal_lines jl
                    WHERE jl.entry_id = %s AND jl.party_id IS NOT NULL
                    LIMIT 1
                    """,
                    (entry_id,),
                )
                if cur.fetchone() is None:
                    return entry["entry_date"], None
                cur.execute(
                    """
                    SELECT p.name AS party_name
                    FROM journal_lines jl
                    INNER JOIN accounts a ON a.id = jl.account_id
                    INNER JOIN parties p ON p.id = jl.party_id
                    WHERE jl.entry_id = %s
                      AND jl.party_id IS NOT NULL
                      AND a.type IN ('revenue', 'expense')
                    ORDER BY ABS(jl.amount) DESC, jl.id ASC
                    LIMIT 1
                    """,
                    (entry_id,),
                )
                pl_row = cur.fetchone()
                if pl_row is not None:
                    return entry["entry_date"], str(pl_row["party_name"])
                cur.execute(
                    """
                    SELECT p.name AS party_name
                    FROM journal_lines jl
                    INNER JOIN parties p ON p.id = jl.party_id
                    WHERE jl.entry_id = %s AND jl.party_id IS NOT NULL
                    ORDER BY ABS(jl.amount) DESC, jl.id ASC
                    LIMIT 1
                    """,
                    (entry_id,),
                )
                fallback = cur.fetchone()
        if fallback is None:
            return entry["entry_date"], None
        return entry["entry_date"], str(fallback["party_name"])

    @staticmethod
    def _insert_journal_entry_attachment_row(
        cur,
        *,
        entry_id: int,
        file_bytes: bytes,
        summary_clean: str,
        ext_ref: str | None,
        mime: str,
        original_name: str | None,
    ) -> JournalEntryAttachmentOut:
        cur.execute(
            f"""
            INSERT INTO attachments (
              blob, summary, external_reference, mime_type, original_filename
            )
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id, summary, external_reference, mime_type,
                      original_filename, {audit_columns_sql()}
            """,
            (file_bytes, summary_clean, ext_ref, mime, original_name),
        )
        att = cur.fetchone()
        assert att is not None
        try:
            cur.execute(
                """
                INSERT INTO journal_entry_attachments (journal_entry_id, attachment_id)
                VALUES (%s, %s)
                """,
                (entry_id, att["id"]),
            )
        except errors.UniqueViolation as exc:
            raise LedgerConflictError(
                "this attachment is already linked to the journal entry",
            ) from exc
        return JournalEntryAttachmentOut.model_validate(att)

    def get_journal_entry_attachment_download(
        self,
        entry_id: int,
        attachment_id: int,
    ) -> tuple[bytes, str, str]:
        with self._connection_factory() as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    SELECT a.blob, a.mime_type, a.original_filename
                    FROM attachments a
                    INNER JOIN journal_entry_attachments j ON j.attachment_id = a.id
                    WHERE j.journal_entry_id = %s AND a.id = %s
                    """,
                    (entry_id, attachment_id),
                )
                row = cur.fetchone()
                if not row:
                    raise LedgerNotFoundError(
                        f"attachment {attachment_id} not found for journal entry {entry_id}",
                    )
        basename = self._attachment_download_basename(
            attachment_id,
            row["mime_type"],
            row["original_filename"],
        )
        return row["blob"], row["mime_type"], basename

    def unlink_journal_entry_attachment(self, entry_id: int, attachment_id: int) -> None:
        with self._connection_factory() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        DELETE FROM journal_entry_attachments
                        WHERE journal_entry_id = %s AND attachment_id = %s
                        """,
                        (entry_id, attachment_id),
                    )
                    if cur.rowcount == 0:
                        raise LedgerNotFoundError(
                            f"attachment {attachment_id} not linked to journal entry {entry_id}",
                        )

    @staticmethod
    def _attachment_download_basename(
        attachment_id: int,
        mime_type: str,
        original_filename: str | None,
    ) -> str:
        if original_filename and str(original_filename).strip():
            return os.path.basename(str(original_filename).strip())
        ext_map = {
            "image/jpeg": ".jpg",
            "image/png": ".png",
            "application/pdf": ".pdf",
        }
        ext = ext_map.get(mime_type, "")
        return f"attachment-{attachment_id}{ext}"
