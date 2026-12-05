"""Capture API (#364, #365): phone uploads that post a Bill or wait for review, and the phone's status lookup."""

from __future__ import annotations

import json
from typing import Annotated, TypeVar
from uuid import UUID

from collections.abc import Callable

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response, status
from pydantic import ValidationError

from tallybadger.api.routes.ledger import get_ledger_service
from tallybadger.api.upload_limits import (
    UploadTooLargeError,
    read_upload_part_limited,
    reject_oversize_content_length,
)
from tallybadger.audit import Actor
from tallybadger.auth.access import authenticate, needs, request_actor
from tallybadger.auth.service import SignedInUser
from tallybadger.captures.models import (
    CaptureDetailOut, CaptureDetails, CaptureDiscard, CaptureListOut, CaptureMerge, CaptureOut,
    CapturePost, CaptureStatus, CaptureStatusOut, CaptureUpdate,
)
from tallybadger.captures.service import CaptureOwnedByAnotherUserError, CaptureService
from tallybadger.ledger.service import (
    LedgerConflictError,
    LedgerNotFoundError,
    LedgerService,
    LedgerValidationError,
)

_T = TypeVar("_T")

router = APIRouter(prefix="", tags=["captures"])

# Room for the form's small JSON part when the PDF limit is tiny.
_MIN_PART_BYTES = 64 * 1024


def get_capture_service(ledger: LedgerService = Depends(get_ledger_service)) -> CaptureService:
    return CaptureService(ledger, ledger._connection_factory)


@router.post(
    "/captures", dependencies=needs("captures:create"), response_model=CaptureOut,
    status_code=status.HTTP_201_CREATED,
)
async def upload_capture(
    request: Request,
    response: Response,
    service: CaptureService = Depends(get_capture_service),
    ledger: LedgerService = Depends(get_ledger_service),
    actor: Actor = Depends(request_actor),
    user: SignedInUser = Depends(authenticate),
) -> CaptureOut:
    try:
        max_bytes = ledger.get_ledger_settings().max_attachment_upload_bytes
        reject_oversize_content_length(request, max_bytes)
        form = await request.form(max_part_size=max(max_bytes, _MIN_PART_BYTES))
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(422, detail="capture file field is required")
        raw_details = form.get("details")
        if not isinstance(raw_details, str):
            raise HTTPException(422, detail="capture details field is required")
        try:
            details = CaptureDetails.model_validate(json.loads(raw_details))
        except json.JSONDecodeError as exc:
            raise HTTPException(422, detail=f"capture details are not valid JSON: {exc}") from exc
        except ValidationError as exc:
            raise HTTPException(422, detail=exc.errors(include_url=False, include_context=False)) from exc
        document = read_upload_part_limited(upload.file, max_bytes)
        if not document.startswith(b"%PDF-"):
            raise HTTPException(
                status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail=f"capture document must be a PDF (file {getattr(upload, 'filename', None)!r})",
            )
        capture, created = service.upload(details, document, actor, user.role_grants)
    except UploadTooLargeError as exc:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=exc.detail) from exc
    except LedgerNotFoundError as exc:
        raise HTTPException(404, detail=str(exc)) from exc
    except LedgerValidationError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    except CaptureOwnedByAnotherUserError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except LedgerConflictError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    if not created:
        response.status_code = status.HTTP_200_OK
    return capture


@router.get(
    "/captures/status", dependencies=needs("captures:create"),
    response_model=list[CaptureStatusOut],
)
def capture_statuses(
    client_ids: Annotated[
        list[str], Query(description="Capture client ids; repeat or comma-separate."),
    ],
    service: CaptureService = Depends(get_capture_service),
    actor: Actor = Depends(request_actor),
) -> list[CaptureStatusOut]:
    parsed: list[UUID] = []
    for chunk in client_ids:
        for part in chunk.split(","):
            if not part.strip():
                continue
            try:
                parsed.append(UUID(part.strip()))
            except ValueError as exc:
                raise HTTPException(422, detail=f"client id {part.strip()!r} is not a UUID") from exc
    return service.statuses_for_uploader(parsed, actor)


def _translated(work: Callable[[], _T]) -> _T:
    """Run ``work``, turning the ledger's errors into HTTP errors: 404 missing, 422 invalid or blocked, 409 conflict."""
    try:
        return work()
    except LedgerNotFoundError as exc:
        raise HTTPException(404, detail=str(exc)) from exc
    except LedgerValidationError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    except LedgerConflictError as exc:
        raise HTTPException(409, detail=str(exc)) from exc


@router.get("/captures", dependencies=needs("captures:read"), response_model=CaptureListOut)
def list_captures(
    status_filter: Annotated[
        CaptureStatus | None,
        Query(alias="status", description="Only Captures in this status; omit for all."),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    service: CaptureService = Depends(get_capture_service),
) -> CaptureListOut:
    """Captures newest first, optionally of one status.

    ``pending_count`` is every Capture still waiting in Capture review, whatever the filter: the
    Captures tab badge. A Capture merged into an existing entry is ``posted`` with ``merged_entry_id``
    set and no ``journal_entry_id``.
    """
    return service.list_captures(status_filter, limit)


@router.get("/captures/{capture_id}", dependencies=needs("captures:read"), response_model=CaptureDetailOut)
def get_capture(
    capture_id: int, service: CaptureService = Depends(get_capture_service),
) -> CaptureDetailOut:
    """One Capture: its details, review reasons, uploader User (``uploaded_by``) and key name
    (``uploaded_via``), the reviewer who resolved it, and ``duplicate_matches``: the existing entries
    and open Bills it may duplicate, matched against the books now (pending Captures only)."""
    return _translated(lambda: service.get_detail(capture_id))


@router.get(
    "/captures/{capture_id}/document", dependencies=needs("captures:read"),
    response_class=Response, responses={200: {"content": {"application/pdf": {}}}},
)
def get_capture_document(
    capture_id: int, service: CaptureService = Depends(get_capture_service),
) -> Response:
    """The Capture's PDF. Only a pending Capture still has one: after post, merge or discard this is 404."""
    document = _translated(lambda: service.get_document(capture_id))
    return Response(
        content=document, media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="capture-{capture_id}.pdf"'},
    )


@router.patch("/captures/{capture_id}", dependencies=needs("captures:review"), response_model=CaptureOut)
def update_capture(
    capture_id: int,
    changes: CaptureUpdate,
    service: CaptureService = Depends(get_capture_service),
    user: SignedInUser = Depends(authenticate),
) -> CaptureOut:
    """Correct a pending Capture's details. Omitted fields are unchanged; ``review_reasons`` are recomputed
    against the books now and the reviewer's own Permissions, so fixing a cause clears its reason.
    409 unless the Capture is pending; 422 for an id that doesn't exist."""
    return _translated(lambda: service.update(capture_id, changes, user.permissions))


@router.post("/captures/{capture_id}/post", dependencies=needs("captures:review"), response_model=CaptureOut)
def post_capture(
    capture_id: int,
    body: Annotated[CapturePost | None, Body()] = None,
    service: CaptureService = Depends(get_capture_service),
    actor: Actor = Depends(request_actor),
    user: SignedInUser = Depends(authenticate),
) -> CaptureOut:
    """Post a pending Capture as a Bill, as the automatic post does, attributed to the reviewer.

    The review rules run again: anything found blocks with 422 (and refreshes ``review_reasons``),
    except a ``possible_duplicate`` once ``duplicates_seen`` is true. The result is ``posted`` with the
    plan and entry ids and no document; ``uploaded_by`` / ``uploaded_via`` still name the phone's User
    and key, and ``reviewed_by`` / ``reviewed_via`` the reviewer. 409 unless pending."""
    seen = bool(body and body.duplicates_seen)
    return _translated(
        lambda: service.post(capture_id, actor, user.permissions, duplicates_seen=seen)
    )


@router.post(
    "/captures/{capture_id}/merge", dependencies=needs("captures:review", "attachments:create"),
    response_model=CaptureOut,
)
def merge_capture(
    capture_id: int,
    body: CaptureMerge,
    service: CaptureService = Depends(get_capture_service),
    actor: Actor = Depends(request_actor),
) -> CaptureOut:
    """Attach a pending Capture's document to an existing journal entry, leaving its lines unchanged.

    The Capture becomes ``posted`` with ``merged_entry_id`` set, no Bill of its own and no document.
    404 for an unknown entry; 409 unless pending."""
    return _translated(lambda: service.merge(capture_id, body.journal_entry_id, actor))


@router.post("/captures/{capture_id}/discard", dependencies=needs("captures:review"), response_model=CaptureOut)
def discard_capture(
    capture_id: int,
    body: Annotated[CaptureDiscard | None, Body()] = None,
    service: CaptureService = Depends(get_capture_service),
    actor: Actor = Depends(request_actor),
) -> CaptureOut:
    """Discard a pending Capture, storing the optional ``reason``. The record stays; the document is dropped.
    409 unless pending."""
    return _translated(lambda: service.discard(capture_id, body.reason if body else None, actor))
