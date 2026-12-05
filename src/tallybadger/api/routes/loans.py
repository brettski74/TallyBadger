"""Loans API (#380): preview, create, list and read Loans; correct terms and record changes (#385)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Response, status

from tallybadger.api.routes.ledger import get_ledger_service
from tallybadger.auth.access import needs
from tallybadger.ledger.service import (
    LedgerConflictError,
    LedgerNotFoundError,
    LedgerService,
    LedgerValidationError,
)
from tallybadger.loans.models import (
    LoanChangeCreate, LoanCreate, LoanListOut, LoanOut, LoanPatch, LoanPreviewOut, LoanStatus, LoanTermsIn,
)
from tallybadger.loans.service import LoanOpeningDifferenceError, LoanService

router = APIRouter(prefix="", tags=["loans"])


def get_loan_service(ledger: LedgerService = Depends(get_ledger_service)) -> LoanService:
    return LoanService(ledger, ledger.connection_factory)


@router.get("/loans", dependencies=needs("loans:read"), response_model=LoanListOut)
def list_loans(
    status: LoanStatus | None = None,
    service: LoanService = Depends(get_loan_service),
) -> LoanListOut:
    return service.list_loans(status)


@router.post("/loans/preview", dependencies=needs("loans:manage"), response_model=LoanPreviewOut)
def preview_loan(payload: LoanTermsIn, service: LoanService = Depends(get_loan_service)) -> LoanPreviewOut:
    return service.preview(payload)


@router.post(
    "/loans", dependencies=needs("loans:manage"), response_model=LoanOut, status_code=status.HTTP_201_CREATED,
)
def create_loan(payload: LoanCreate, service: LoanService = Depends(get_loan_service)) -> LoanOut:
    with _http_errors():
        return service.create(payload)


@router.get("/loans/{loan_id}", dependencies=needs("loans:read"), response_model=LoanOut)
def get_loan(loan_id: int, service: LoanService = Depends(get_loan_service)) -> LoanOut:
    with _http_errors():
        return service.get(loan_id)


@router.patch("/loans/{loan_id}", dependencies=needs("loans:manage"), response_model=LoanOut)
def patch_loan(loan_id: int, payload: LoanPatch, service: LoanService = Depends(get_loan_service)) -> LoanOut:
    with _http_errors():
        return service.patch(loan_id, payload)


@router.post(
    "/loans/{loan_id}/changes", dependencies=needs("loans:manage"), response_model=LoanOut,
    status_code=status.HTTP_201_CREATED,
)
def add_loan_change(
    loan_id: int, payload: LoanChangeCreate, service: LoanService = Depends(get_loan_service),
) -> LoanOut:
    with _http_errors():
        return service.add_change(loan_id, payload)


@router.delete(
    "/loans/{loan_id}/changes/{change_id}", dependencies=needs("loans:manage"),
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_loan_change(loan_id: int, change_id: int, service: LoanService = Depends(get_loan_service)) -> Response:
    with _http_errors():
        service.delete_change(loan_id, change_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@contextmanager
def _http_errors() -> Iterator[None]:
    """404 missing, 422 invalid (the opening difference with its figures), 409 conflict."""
    try:
        yield
    except LedgerNotFoundError as exc:
        raise HTTPException(404, detail=str(exc)) from exc
    except LoanOpeningDifferenceError as exc:
        raise HTTPException(422, detail={
            "code": "opening_difference",
            "message": str(exc),
            "account_balance": str(exc.account_balance),
            "opening_balance": str(exc.opening_balance),
            "difference": str(exc.difference),
        }) from exc
    except LedgerValidationError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    except LedgerConflictError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
