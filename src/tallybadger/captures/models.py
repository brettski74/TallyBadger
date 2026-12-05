"""Capture request and response shapes (#364)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, field_validator

from tallybadger.audit import Audited

PaymentKind = Literal["unpaid", "card_or_transfer", "cash"]
CaptureStatus = Literal["pending_review", "posted", "discarded"]


class CaptureDetails(BaseModel):
    """The JSON ``details`` part of ``POST /captures``: what the owner entered on the phone."""

    client_id: UUID
    party_id: int | None = Field(default=None, gt=0)
    party_name: str | None = Field(default=None, max_length=200)
    expense_account_id: int = Field(gt=0)
    amount: Decimal = Field(gt=Decimal("0"), max_digits=18, decimal_places=2)
    bill_date: date
    due_date: date | None = None
    summary: str = Field(min_length=1, max_length=200)
    external_reference: str | None = Field(default=None, max_length=500)
    payment_kind: PaymentKind
    cash_account_id: int | None = Field(default=None, gt=0)
    captured_at: AwareDatetime
    page_count: int | None = Field(default=None, gt=0)

    @field_validator("summary")
    @classmethod
    def _summary_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("summary must not be blank")
        return value

    @field_validator("party_name", "external_reference")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return value.strip()


ReviewCode = Literal[
    "unknown_party", "inactive_party", "inactive_account", "invalid_cash_account",
    "possible_duplicate", "not_permitted", "post_failed",
]


class DuplicateMatch(BaseModel):
    """An existing journal entry (and its open payable obligation, if any) a Capture may duplicate."""

    journal_entry_id: int
    obligation_id: int | None = None
    entry_date: date
    amount: Decimal
    summary: str


class ReviewReason(BaseModel):
    """Why a Capture waits in Capture review (#365); ``matches`` is set for ``possible_duplicate``."""

    code: ReviewCode
    message: str
    matches: list[DuplicateMatch] = []


class CaptureOut(Audited):
    id: int
    client_id: UUID
    status: CaptureStatus
    review_reasons: list[ReviewReason] = []
    party_id: int | None
    party_name: str | None
    expense_account_id: int
    amount: Decimal
    bill_date: date
    due_date: date | None
    summary: str
    external_reference: str | None
    payment_kind: PaymentKind
    cash_account_id: int | None
    captured_at: datetime
    mime_type: str
    page_count: int | None
    has_document: bool
    accrual_plan_id: int | None
    journal_entry_id: int | None
    settlement_entry_id: int | None
    merged_entry_id: int | None
    uploaded_by: str
    uploaded_via: str | None
    discard_reason: str | None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class CaptureStatusOut(BaseModel):
    client_id: UUID
    status: CaptureStatus
    review_reasons: list[ReviewReason] = []
