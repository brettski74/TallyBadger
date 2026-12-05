from functools import lru_cache

import io
from datetime import date, datetime

import pendulum
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from starlette.responses import StreamingResponse

from tallybadger.audit import Actor
from tallybadger.auth.access import needs, request_actor, requires_any
from tallybadger.api.upload_limits import (
    UploadTooLargeError,
    read_upload_part_limited,
    reject_oversize_content_length,
)

from tallybadger.core.timezone import application_timezone_name
from tallybadger.ledger.date_range_math import DateRangeMathError, parse_optional_entry_date_expression
from tallybadger.ledger.models import (
    AccountCreate,
    AccountLedgerLineOut,
    AccountOut,
    AccountUpdate,
    AccrualObligationOut,
    AccrualPlanCreate,
    AccrualPlanScanCreate,
    AccrualPlanScanResult,
    AccrualPlanDetailResponse,
    AccrualPlanListResponse,
    AccrualPlanOut,
    AccrualPlanSettlementStatus,
    AccrualPreviewItem,
    LedgerSettingsOut,
    LedgerSettingsUpdate,
    ObligationStatusUpdate,
    PartyCreate,
    PartyOut,
    PartyUpdate,
    JournalEntryAttachmentOut,
    JournalEntryListItem,
    JournalEntryOut,
    JournalEntryScanAttach,
    JournalEntrySettlementPreviewOut,
    JournalEntryWrite,
    SettlementOut,
    SettlementWrite,
)
from tallybadger.ledger.service import (
    LedgerConflictError,
    LedgerNotFoundError,
    LedgerService,
    LedgerSettingsValidationError,
    LedgerValidationError,
    ScannerIntegrationError,
)
from tallybadger.scanner.backend import ScanBackend, get_scan_backend_for_settings

router = APIRouter(prefix="", tags=["ledger"])


def _attachment_content_disposition(filename: str) -> str:
    escaped = filename.replace("\\", "\\\\").replace('"', '\\"')
    utf8 = quote(filename, safe="")
    return f'attachment; filename="{escaped}"; filename*=UTF-8\'\'{utf8}'


@lru_cache
def _ledger_service() -> LedgerService:
    return LedgerService()


def get_ledger_service(actor: Actor = Depends(request_actor)) -> LedgerService:
    return _ledger_service().acting_as(actor)


def get_scan_backend_dep(
    service: LedgerService = Depends(get_ledger_service),
) -> ScanBackend:
    return get_scan_backend_for_settings(service._scan_settings())


@router.get("/accounts", dependencies=needs("accounts:read"), response_model=list[AccountOut])
def list_accounts(service: LedgerService = Depends(get_ledger_service)) -> list[AccountOut]:
    return service.list_accounts()


PartyRoleParam = Literal["customer", "vendor", "both", "other"]


@router.get("/parties", dependencies=needs("parties:read"), response_model=list[PartyOut])
def list_parties(
    name: str | None = Query(
        default=None,
        description="Case-insensitive POSIX regular expression matched against party name.",
    ),
    is_active: bool | None = None,
    roles: Annotated[
        list[PartyRoleParam] | None,
        Query(description="Repeat for each role filter (OR within facet)."),
    ] = None,
    subtypes: Annotated[
        list[str] | None,
        Query(
            description=(
                "Repeat for each subtype filter (OR within facet). "
                "Use the literal token __null__ for parties with null or empty subtype."
            ),
        ),
    ] = None,
    sort: Annotated[
        list[str] | None,
        Query(
            description=(
                "Sort keys in priority order, each field:asc or field:desc. "
                "Allowed fields: name, role, subtype, is_active. "
                "When omitted, sorts by name ascending then id ascending."
            ),
        ),
    ] = None,
    service: LedgerService = Depends(get_ledger_service),
) -> list[PartyOut]:
    try:
        return service.list_parties(
            name_pattern=name,
            is_active=is_active,
            roles=roles,
            subtype_tokens=subtypes,
            sort_tokens=sort,
        )
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/parties/subtype-suggestions", dependencies=needs("parties:read"), response_model=list[str])
def list_party_subtype_suggestions(service: LedgerService = Depends(get_ledger_service)) -> list[str]:
    return service.list_party_subtype_suggestions()


@router.post("/accounts", dependencies=needs("accounts:create"), response_model=AccountOut, status_code=status.HTTP_201_CREATED)
def create_account(
    payload: AccountCreate,
    service: LedgerService = Depends(get_ledger_service),
) -> AccountOut:
    try:
        return service.create_account(payload)
    except LedgerConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/parties", dependencies=needs("parties:create"), response_model=PartyOut, status_code=status.HTTP_201_CREATED)
def create_party(
    payload: PartyCreate,
    service: LedgerService = Depends(get_ledger_service),
) -> PartyOut:
    try:
        return service.create_party(payload)
    except LedgerConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.patch("/accounts/{account_id}", dependencies=needs("accounts:update"), response_model=AccountOut)
def update_account(
    account_id: int,
    payload: AccountUpdate,
    service: LedgerService = Depends(get_ledger_service),
) -> AccountOut:
    try:
        return service.update_account(account_id, payload)
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LedgerConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/parties/{party_id}", dependencies=needs("parties:update"), response_model=PartyOut)
def update_party(
    party_id: int,
    payload: PartyUpdate,
    service: LedgerService = Depends(get_ledger_service),
) -> PartyOut:
    try:
        return service.update_party(party_id, payload)
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LedgerConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/accrual-plans", dependencies=needs("accrual-plans:read"), response_model=AccrualPlanListResponse)
def list_accrual_plans(
    party_ids: Annotated[list[int] | None, Query()] = None,
    target_account_ids: Annotated[list[int] | None, Query()] = None,
    from_date: date | None = None,
    to_date: date | None = None,
    name: str | None = Query(
        default=None,
        min_length=1,
        max_length=120,
        description="Case-insensitive POSIX regular expression matched against plan name.",
    ),
    settlement_status: AccrualPlanSettlementStatus | None = Query(
        default=None,
        description=(
            "Plan-level settlement bucket (#159). Omitted means no filter (same as 'any'). "
            "The register UI defaults to 'open' on first load."
        ),
    ),
    include_filter_options: bool = Query(
        default=False,
        description=(
            "When true, include distinct party_id / target_account_id "
            "values from all plans (for filter dropdowns)."
        ),
    ),
    service: LedgerService = Depends(get_ledger_service),
) -> AccrualPlanListResponse:
    try:
        return service.list_accrual_plans(
            party_ids=party_ids,
            target_account_ids=target_account_ids,
            from_date=from_date,
            to_date=to_date,
            name=name,
            settlement_status=settlement_status,
            include_filter_options=include_filter_options,
        )
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/accrual-plans/{plan_id}", dependencies=needs("accrual-plans:read"), response_model=AccrualPlanDetailResponse)
def get_accrual_plan_detail(
    plan_id: int,
    service: LedgerService = Depends(get_ledger_service),
) -> AccrualPlanDetailResponse:
    try:
        return service.get_accrual_plan_detail(plan_id)
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/accrual-plans/preview", dependencies=needs("accrual-plans:create"), response_model=list[AccrualPreviewItem])
def preview_accrual_plan(
    payload: AccrualPlanCreate,
    service: LedgerService = Depends(get_ledger_service),
) -> list[AccrualPreviewItem]:
    try:
        return service.preview_accrual_plan(payload)
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/accrual-plans", dependencies=needs("accrual-plans:create"),
    response_model=AccrualPlanOut,
    status_code=status.HTTP_201_CREATED,
)
def create_accrual_plan(
    payload: AccrualPlanCreate,
    service: LedgerService = Depends(get_ledger_service),
) -> AccrualPlanOut:
    try:
        return service.create_accrual_plan(payload)
    except LedgerConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/accrual-plans/scan", dependencies=needs("accrual-plans:create", "scanner:use"),
    response_model=AccrualPlanScanResult,
    status_code=status.HTTP_201_CREATED,
)
def scan_accrual_plan(
    payload: AccrualPlanScanCreate,
    service: LedgerService = Depends(get_ledger_service),
    scan_backend: ScanBackend = Depends(get_scan_backend_dep),
) -> AccrualPlanScanResult:
    try:
        return service.scan_and_create_accrual_plan(payload, scan_backend=scan_backend)
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ScannerIntegrationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except LedgerConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.patch("/accrual-plans/{plan_id}", dependencies=needs("accrual-plans:update"), response_model=AccrualPlanOut)
def update_accrual_plan(
    plan_id: int,
    payload: AccrualPlanCreate,
    service: LedgerService = Depends(get_ledger_service),
) -> AccrualPlanOut:
    try:
        return service.update_accrual_plan(plan_id, payload)
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LedgerConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/accrual-plans/{plan_id}", dependencies=needs("accrual-plans:delete"), status_code=status.HTTP_204_NO_CONTENT)
def cancel_accrual_plan(
    plan_id: int,
    service: LedgerService = Depends(get_ledger_service),
) -> None:
    try:
        service.cancel_accrual_plan(plan_id)
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LedgerConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get(
    "/ledger-settings",
    dependencies=[Depends(requires_any("ledger-settings:read", "accounts:read"))],
    response_model=LedgerSettingsOut,
)
def get_ledger_settings(service: LedgerService = Depends(get_ledger_service)) -> LedgerSettingsOut:
    return service.get_ledger_settings()


@router.patch("/ledger-settings", dependencies=needs("ledger-settings:update"), response_model=LedgerSettingsOut)
def update_ledger_settings(
    payload: LedgerSettingsUpdate,
    service: LedgerService = Depends(get_ledger_service),
) -> LedgerSettingsOut:
    try:
        return service.update_ledger_settings(payload)
    except LedgerSettingsValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Ledger settings validation failed",
                "errors": exc.errors,
            },
        ) from exc
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/obligations/{party_id}", dependencies=needs("obligations:read"), response_model=list[AccrualObligationOut])
def list_open_obligations(
    party_id: int,
    service: LedgerService = Depends(get_ledger_service),
) -> list[AccrualObligationOut]:
    return service.list_open_obligations(party_id)


@router.patch("/obligations/{obligation_id}/status", dependencies=needs("obligations:update"), response_model=AccrualObligationOut)
def update_obligation_status(
    obligation_id: int,
    payload: ObligationStatusUpdate,
    service: LedgerService = Depends(get_ledger_service),
) -> AccrualObligationOut:
    try:
        return service.update_obligation_status(obligation_id, payload)
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/settlements", dependencies=needs("settlements:create"), response_model=SettlementOut, status_code=status.HTTP_201_CREATED)
def create_settlement(
    payload: SettlementWrite,
    service: LedgerService = Depends(get_ledger_service),
) -> SettlementOut:
    try:
        return service.record_settlement(payload)
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/journal-entries", dependencies=needs("journal-entries:read"), response_model=list[JournalEntryListItem])
def list_journal_entries(
    from_date: str | None = Query(
        default=None,
        description="Inclusive start: Elasticsearch date math or plain ISO date (e.g. now/y).",
    ),
    to_date: str | None = Query(
        default=None,
        description="Inclusive end: Elasticsearch date math or plain ISO date (e.g. now).",
    ),
    needs_review: bool | None = None,
    account_ids: Annotated[list[int] | None, Query()] = None,
    party_ids: Annotated[list[int] | None, Query()] = None,
    accrual_plan_ids: Annotated[list[int] | None, Query()] = None,
    amount_low: int | None = Query(default=None, ge=0),
    amount_high: int | None = Query(default=None, ge=0),
    cheque_association: Literal["any", "with_cheque", "without_cheque"] = "any",
    import_batch_id: int | None = Query(default=None, gt=0),
    import_basename: str | None = Query(default=None, min_length=1, max_length=512),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    sort: Annotated[
        list[str] | None,
        Query(
            description=(
                "Sort keys in priority order, each `field:asc` or `field:desc`. "
                "When omitted, sorts by entry_date descending then id descending."
            ),
        ),
    ] = None,
    anchor: str | None = Query(
        default=None,
        description="Optional ISO datetime anchor for resolving date math (mainly for tests).",
    ),
    service: LedgerService = Depends(get_ledger_service),
) -> list[JournalEntryListItem]:
    try:
        anchor_dt: datetime | None = None
        if anchor is not None and anchor.strip():
            try:
                anchor_dt = pendulum.parse(anchor.strip()).in_timezone(
                    application_timezone_name(),
                )
            except Exception as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"could not parse anchor {anchor.strip()!r}: {exc}",
                ) from exc
        resolved_from = parse_optional_entry_date_expression(from_date, anchor=anchor_dt)
        resolved_to = parse_optional_entry_date_expression(to_date, anchor=anchor_dt)
        return service.list_entries(
            from_date=resolved_from,
            to_date=resolved_to,
            needs_review=needs_review,
            account_ids=account_ids,
            party_ids=party_ids,
            accrual_plan_ids=accrual_plan_ids,
            amount_low=amount_low,
            amount_high=amount_high,
            cheque_association=cheque_association,
            import_batch_id=import_batch_id,
            import_basename=import_basename,
            limit=limit,
            offset=offset,
            sort_tokens=sort,
        )
    except DateRangeMathError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/journal-entries/settlement-preview", dependencies=needs("journal-entries:read"),
    response_model=JournalEntrySettlementPreviewOut | None,
)
def preview_journal_entry_settlement(
    payload: JournalEntryWrite,
    service: LedgerService = Depends(get_ledger_service),
) -> JournalEntrySettlementPreviewOut | None:
    try:
        return service.preview_journal_entry_settlement(payload)
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/journal-entries", dependencies=needs("journal-entries:create"),
    response_model=JournalEntryOut,
    status_code=status.HTTP_201_CREATED,
)
def create_journal_entry(
    payload: JournalEntryWrite,
    service: LedgerService = Depends(get_ledger_service),
) -> JournalEntryOut:
    try:
        return service.create_entry(payload)
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/accounts/{account_id}/lines", dependencies=needs("accounts:read"), response_model=list[AccountLedgerLineOut])
def list_account_lines(
    account_id: int,
    from_date: date | None = None,
    to_date: date | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    service: LedgerService = Depends(get_ledger_service),
) -> list[AccountLedgerLineOut]:
    try:
        return service.list_account_lines(
            account_id,
            from_date=from_date,
            to_date=to_date,
            limit=limit,
            offset=offset,
        )
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/journal-entries/{entry_id}", dependencies=needs("journal-entries:read"), response_model=JournalEntryOut)
def get_journal_entry(
    entry_id: int,
    service: LedgerService = Depends(get_ledger_service),
) -> JournalEntryOut:
    try:
        return service.get_entry(entry_id)
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete(
    "/journal-entries/{entry_id}/review-messages/{message_id}", dependencies=needs("journal-entries:update"),
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_journal_entry_review_message(
    entry_id: int,
    message_id: int,
    service: LedgerService = Depends(get_ledger_service),
) -> None:
    try:
        service.delete_journal_entry_review_message(entry_id, message_id)
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.put("/journal-entries/{entry_id}", dependencies=needs("journal-entries:update"), response_model=JournalEntryOut)
def update_journal_entry(
    entry_id: int,
    payload: JournalEntryWrite,
    service: LedgerService = Depends(get_ledger_service),
) -> JournalEntryOut:
    try:
        return service.update_entry(entry_id, payload)
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LedgerConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/journal-entries/{entry_id}", dependencies=needs("journal-entries:delete"), status_code=status.HTTP_204_NO_CONTENT)
def delete_journal_entry(
    entry_id: int,
    service: LedgerService = Depends(get_ledger_service),
) -> None:
    try:
        service.delete_entry(entry_id)
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LedgerConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/journal-entries/{entry_id}/attachments", dependencies=needs("attachments:read"),
    response_model=list[JournalEntryAttachmentOut],
)
def list_journal_entry_attachments(
    entry_id: int,
    service: LedgerService = Depends(get_ledger_service),
) -> list[JournalEntryAttachmentOut]:
    try:
        return service.list_journal_entry_attachments(entry_id)
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/journal-entries/{entry_id}/attachments", dependencies=needs("attachments:create"),
    response_model=JournalEntryAttachmentOut,
    status_code=status.HTTP_201_CREATED,
)
async def upload_journal_entry_attachment(
    entry_id: int,
    request: Request,
    service: LedgerService = Depends(get_ledger_service),
) -> JournalEntryAttachmentOut:
    try:
        settings = service.get_ledger_settings()
        max_bytes = settings.max_attachment_upload_bytes
        reject_oversize_content_length(request, max_bytes)
        form = await request.form(max_part_size=max_bytes)
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="attachment file field is required",
            )
        summary_raw = form.get("summary")
        if summary_raw is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="summary field is required",
            )
        summary = str(summary_raw)
        ext_raw = form.get("external_reference")
        external_reference = str(ext_raw) if ext_raw is not None else None
        raw = read_upload_part_limited(upload.file, max_bytes)
        filename = getattr(upload, "filename", None)
        return service.add_journal_entry_attachment(
            entry_id,
            file_bytes=raw,
            upload_filename=filename,
            summary=summary,
            external_reference=external_reference,
        )
    except UploadTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=exc.detail,
        ) from exc
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LedgerConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post(
    "/journal-entries/{entry_id}/attachments/scan", dependencies=needs("attachments:create", "scanner:use"),
    response_model=JournalEntryAttachmentOut,
    status_code=status.HTTP_201_CREATED,
)
def scan_journal_entry_attachment(
    entry_id: int,
    payload: JournalEntryScanAttach,
    service: LedgerService = Depends(get_ledger_service),
    scan_backend: ScanBackend = Depends(get_scan_backend_dep),
) -> JournalEntryAttachmentOut:
    try:
        return service.scan_and_attach_journal_entry(
            entry_id,
            summary=payload.summary,
            external_reference=payload.external_reference,
            scan_backend=scan_backend,
        )
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LedgerValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ScannerIntegrationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except LedgerConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/journal-entries/{entry_id}/attachments/{attachment_id}", dependencies=needs("attachments:read"))
def download_journal_entry_attachment(
    entry_id: int,
    attachment_id: int,
    service: LedgerService = Depends(get_ledger_service),
) -> StreamingResponse:
    try:
        blob, mime, basename = service.get_journal_entry_attachment_download(
            entry_id,
            attachment_id,
        )
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    headers = {"Content-Disposition": _attachment_content_disposition(basename)}
    return StreamingResponse(io.BytesIO(blob), media_type=mime, headers=headers)


@router.delete(
    "/journal-entries/{entry_id}/attachments/{attachment_id}", dependencies=needs("attachments:delete"),
    status_code=status.HTTP_204_NO_CONTENT,
)
def unlink_journal_entry_attachment(
    entry_id: int,
    attachment_id: int,
    service: LedgerService = Depends(get_ledger_service),
) -> None:
    try:
        service.unlink_journal_entry_attachment(entry_id, attachment_id)
    except LedgerNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
