"""Loans API (#380): preview, create, list and read Loans; post interest to date on demand (#382);
Loan reconciliations (#383); the schedule view and its CSV (#384); correct terms and record changes (#385);
Renew (#387); Pay out (#388); acknowledge warnings (#386)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status

from tallybadger.api.loan_schedule_export import loan_schedule_csv_bytes, loan_schedule_filename
from tallybadger.api.downloads import attachment_content_disposition
from tallybadger.api.routes.ledger import get_ledger_service
from tallybadger.auth.access import needs
from tallybadger.ledger.service import (
    LedgerConflictError,
    LedgerNotFoundError,
    LedgerService,
    LedgerValidationError,
)
from tallybadger.loans.models import (
    InterestChargesIn,
    LoanChangeCreate,
    LoanCreate,
    LoanListOut,
    LoanOut,
    LoanPatch,
    LoanPayoutIn,
    LoanPreviewOut,
    LoanReconciliationCreate,
    LoanRenew,
    LoanScheduleOut,
    LoanStatus,
    LoanPreviewIn,
    StandardPaymentIn,
    StandardPaymentOut,
)
from tallybadger.loans.calc import standard_payment
from tallybadger.loans.service import LoanOpeningDifferenceError, LoanPayoutBalanceError, LoanService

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
def preview_loan(payload: LoanPreviewIn, service: LoanService = Depends(get_loan_service)) -> LoanPreviewOut:
    return service.preview(payload)


@router.post("/loans/standard-payment", dependencies=needs("loans:manage"), response_model=StandardPaymentOut)
def loan_standard_payment(payload: StandardPaymentIn) -> StandardPaymentOut:
    """The standard payment alone, for the New Loan form before the dates that the preview needs are in."""
    return StandardPaymentOut(
        standard_payment=standard_payment(
            payload.opening_balance, payload.annual_rate, payload.compounding, payload.payment_frequency,
            payload.amortization_months,
        ),
    )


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


@router.post("/loans/{loan_id}/interest-charges", dependencies=needs("loans:manage"), response_model=LoanOut)
def post_interest_charges(
    loan_id: int, payload: InterestChargesIn, service: LoanService = Depends(get_loan_service),
) -> LoanOut:
    """Post the Loan's Interest charges up to ``as_of`` on demand (#382)."""
    with _http_errors():
        return service.post_interest_to(loan_id, payload.as_of)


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


@router.post(
    "/loans/{loan_id}/reconciliations", dependencies=needs("loans:manage"), response_model=LoanOut,
    status_code=status.HTTP_201_CREATED,
)
def reconcile_loan(
    loan_id: int, payload: LoanReconciliationCreate, service: LoanService = Depends(get_loan_service),
) -> LoanOut:
    with _http_errors():
        return service.reconcile(loan_id, payload)


@router.delete(
    "/loans/{loan_id}/reconciliations/{reconciliation_id}", dependencies=needs("loans:manage"),
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_loan_reconciliation(
    loan_id: int, reconciliation_id: int, service: LoanService = Depends(get_loan_service),
) -> Response:
    with _http_errors():
        service.remove_reconciliation(loan_id, reconciliation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/loans/{loan_id}/renew", dependencies=needs("loans:manage"), response_model=LoanOut,
    status_code=status.HTTP_201_CREATED,
)
def renew_loan(loan_id: int, payload: LoanRenew, service: LoanService = Depends(get_loan_service)) -> LoanOut:
    """Close the matured Loan at the lender's balance and create its Renewal (#387); returns the Renewal."""
    with _http_errors():
        return service.renew(loan_id, payload)


@router.post("/loans/{loan_id}/payout", dependencies=needs("loans:manage"), response_model=LoanOut)
def pay_out_loan(loan_id: int, payload: LoanPayoutIn, service: LoanService = Depends(get_loan_service)) -> LoanOut:
    """End the Loan early (#388): Interest charges to the payout date, the penalty, a closing reconciliation."""
    with _http_errors():
        return service.payout(loan_id, payload)


@router.post(
    "/loans/{loan_id}/warnings/{key}/acknowledge", dependencies=needs("loans:manage"), response_model=LoanOut,
)
def acknowledge_loan_warning(loan_id: int, key: str, service: LoanService = Depends(get_loan_service)) -> LoanOut:
    """Acknowledge a live warning by key (``<kind>:<YYYY-MM-DD>``, #386); it stops counting toward the badge."""
    with _http_errors():
        return service.acknowledge_warning(loan_id, key)


@router.get("/loans/{loan_id}/schedule", dependencies=needs("loans:read"), response_model=LoanScheduleOut)
def get_loan_schedule(
    loan_id: int,
    format: Literal["json", "csv"] = "json",
    service: LoanService = Depends(get_loan_service),
):
    """Actual rows to today, unposted interest, projected rows, interest by year, balance at maturity."""
    with _http_errors():
        view = service.schedule(loan_id)
        if format == "json":
            return view
        loan = service.get(loan_id)
    filename = loan_schedule_filename(loan.name, view.as_of)
    return Response(
        content=loan_schedule_csv_bytes(view, maturity_date=loan.maturity_date),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": attachment_content_disposition(filename)},
    )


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
    except LoanPayoutBalanceError as exc:
        raise HTTPException(422, detail={
            "code": "payout_remaining_balance",
            "message": str(exc),
            "remaining_balance": str(exc.remaining_balance),
        }) from exc
    except LedgerValidationError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    except LedgerConflictError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
