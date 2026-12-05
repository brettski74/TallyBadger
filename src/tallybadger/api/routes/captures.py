"""Capture API (#364, #365): phone uploads that post a Bill or wait for review, and the phone's status lookup."""

from __future__ import annotations

import json
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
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
from tallybadger.captures.models import CaptureDetails, CaptureOut, CaptureStatusOut
from tallybadger.captures.service import CaptureOwnedByAnotherUserError, CaptureService
from tallybadger.ledger.service import (
    LedgerConflictError,
    LedgerNotFoundError,
    LedgerService,
    LedgerValidationError,
)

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
