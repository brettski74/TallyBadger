"""Loan request and response shapes (#380). Rates are nominal annual percentages."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, computed_field, field_validator, model_validator

from tallybadger.audit import Audited
from tallybadger.loans.calc import (
    Compounding, InterestAdjustmentMode, LoanTerms, OddDaysMethod, PaymentFrequency, RowKind, period_start,
    renewal_defaults,
)
from tallybadger.loans.warnings import WarningKind

LoanStatus = Literal["active", "matured", "paid_out"]
RateChangePolicy = Literal["held", "recalculated"]


class LoanTermsIn(BaseModel):
    """What a Loan's payment and Amortization schedule are worked out from."""

    start_date: date
    maturity_date: date
    amortization_months: int = Field(gt=0, le=1200)
    compounding: Compounding = "semi_annual"
    odd_days_method: OddDaysMethod = "simple"
    """How interest is charged for an interval that isn't exactly one scheduled period."""
    payment_frequency: PaymentFrequency
    first_payment_date: date
    second_payment_day: int | None = Field(default=None, ge=1, le=31)
    interest_adjustment_mode: InterestAdjustmentMode | None = None
    """How the interest adjustment for a new advance is paid; omitted, there is none.

    The interest adjustment date is worked out: one payment period before the first payment.
    """
    opening_balance: Decimal = Field(gt=Decimal("0"), max_digits=18, decimal_places=2)
    """The balance owed at the end of the start date: the advance for a new Loan, the lender's figure otherwise."""
    annual_rate: Decimal = Field(ge=Decimal("0"), le=Decimal("100"), max_digits=9, decimal_places=6)
    payment: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=18, decimal_places=2)
    """The lender's payment; omitted, the standard payment is used."""

    @model_validator(mode="after")
    def _consistent(self):
        if self.maturity_date <= self.start_date:
            raise ValueError(
                f"maturity_date {self.maturity_date} must be after start_date {self.start_date}"
            )
        if not self.start_date < self.first_payment_date <= self.maturity_date:
            raise ValueError(
                f"first_payment_date {self.first_payment_date} must be after start_date {self.start_date} "
                f"and on or before maturity_date {self.maturity_date}"
            )
        semi_monthly = self.payment_frequency == "semi_monthly"
        if semi_monthly and self.second_payment_day is None:
            raise ValueError("second_payment_day is required for semi_monthly payments")
        if not semi_monthly and self.second_payment_day is not None:
            raise ValueError(
                f"second_payment_day {self.second_payment_day} is only for semi_monthly payments, "
                f"not {self.payment_frequency}"
            )
        if semi_monthly and self.second_payment_day == self.first_payment_date.day:
            raise ValueError(
                f"second_payment_day {self.second_payment_day} must differ from the first payment's day"
            )
        iad = self.interest_adjustment_date
        if iad is not None and iad <= self.start_date:
            raise ValueError(
                f"an interest adjustment needs the interest adjustment date {iad} (one period before the "
                f"first payment {self.first_payment_date}) to be after start_date {self.start_date}; "
                "choose no interest adjustment, or a later first payment date"
            )
        return self

    @property
    def interest_adjustment_date(self) -> date | None:
        """One payment period before the first payment, when there is an interest adjustment."""
        if self.interest_adjustment_mode is None:
            return None
        return period_start(self._regular_terms(), self.first_payment_date)

    def _regular_terms(self) -> LoanTerms:
        return LoanTerms(
            start_date=self.start_date,
            maturity_date=self.maturity_date,
            amortization_months=self.amortization_months,
            compounding=self.compounding,
            payment_frequency=self.payment_frequency,
            first_payment_date=self.first_payment_date,
            second_payment_day=self.second_payment_day,
            odd_days_method=self.odd_days_method,
        )

    def calc_terms(self) -> LoanTerms:
        return LoanTerms(
            start_date=self.start_date,
            maturity_date=self.maturity_date,
            amortization_months=self.amortization_months,
            compounding=self.compounding,
            payment_frequency=self.payment_frequency,
            first_payment_date=self.first_payment_date,
            second_payment_day=self.second_payment_day,
            interest_adjustment_date=self.interest_adjustment_date,
            interest_adjustment_mode=self.interest_adjustment_mode,
            odd_days_method=self.odd_days_method,
        )


class LoanCreate(LoanTermsIn):
    """``POST /loans``. A new Loan names its advance; an existing one starts from a statement balance."""

    name: str = Field(min_length=1, max_length=200)
    lender_party_id: int = Field(gt=0)
    liability_account_id: int = Field(gt=0)
    interest_account_id: int = Field(gt=0)
    advance_date: date | None = None
    original_principal: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=18, decimal_places=2)
    rate_change_policy: RateChangePolicy = "held"
    grace_days: int = Field(default=5, ge=0, le=60)
    adjustment_account_id: int | None = Field(default=None, gt=0)
    """Absorbs any difference between the account balance and the opening balance at the start date."""

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value

    @model_validator(mode="after")
    def _advance(self):
        if self.advance_date is not None and self.advance_date > self.start_date:
            raise ValueError(
                f"advance_date {self.advance_date} must be on or before start_date {self.start_date}"
            )
        if self.liability_account_id == self.interest_account_id:
            raise ValueError("the liability account and the interest expense account must differ")
        return self


class InterestChargesIn(BaseModel):
    """Post a Loan's Interest charges up to ``as_of`` (not after today), with a partial one on it."""

    as_of: date


class ScheduleRowOut(BaseModel):
    date: date
    kind: RowKind
    payment: Decimal
    interest: Decimal
    principal: Decimal
    balance: Decimal


class StandardPaymentIn(BaseModel):
    """``POST /loans/standard-payment``: just the terms the standard payment is worked out from."""

    opening_balance: Decimal = Field(gt=Decimal("0"), max_digits=18, decimal_places=2)
    annual_rate: Decimal = Field(ge=Decimal("0"), le=Decimal("100"), max_digits=9, decimal_places=6)
    compounding: Compounding = "semi_annual"
    payment_frequency: PaymentFrequency
    amortization_months: int = Field(gt=0, le=1200)


class StandardPaymentOut(BaseModel):
    standard_payment: Decimal


class LoanPreviewIn(LoanTermsIn):
    """``POST /loans/preview``: the terms, and optionally the lender's figure to check them against."""

    first_payment_balance: Decimal | None = Field(default=None, ge=Decimal("0"), max_digits=18, decimal_places=2)
    """The lender's balance after the first payment, e.g. from a statement, to cross-check the terms."""


class FirstPaymentSuggestionOut(BaseModel):
    """Terms that differ from those given and reproduce the lender's balance after the first payment."""

    start_date: date
    odd_days_method: OddDaysMethod
    calculated_balance: Decimal


class FirstPaymentCheckOut(BaseModel):
    first_payment_date: date
    lender_balance: Decimal
    calculated_balance: Decimal
    difference: Decimal
    """Ours less the lender's."""
    matches: bool
    suggestions: list[FirstPaymentSuggestionOut]


class LoanPreviewOut(BaseModel):
    standard_payment: Decimal
    payment: Decimal
    rows: list[ScheduleRowOut]
    balance_at_maturity: Decimal
    first_payment_check: FirstPaymentCheckOut | None = None


class LoanChangeOut(Audited):
    id: int
    effective_date: date
    annual_rate: Decimal | None
    payment: Decimal | None
    created_at: datetime
    updated_at: datetime


class LoanReconciliationCreate(BaseModel):
    """``POST /loans/{id}/reconciliations``: the lender's balance on a statement date, taken as the truth."""

    reconciled_on: date
    lender_balance: Decimal = Field(ge=Decimal("0"), max_digits=18, decimal_places=2)
    adjustment_account_id: int | None = Field(default=None, gt=0)
    """Absorbs any difference; omitted, the Loan's interest expense account."""


RenewAccount = Literal["reuse", "new"]


class LoanRenew(BaseModel):
    """``POST /loans/{id}/renew`` (#387): the lender's balance at maturity and what changes.

    Omitted fields are filled in from the maturing Loan: name, lender, interest account,
    remaining amortization, payment frequency (and second day), compounding, odd-days method,
    payment-change policy and grace period. ``account`` defaults to ``reuse`` for the same lender and ``new``
    for a different one.
    """

    lender_balance: Decimal = Field(gt=Decimal("0"), max_digits=18, decimal_places=2)
    """The lender's balance at the maturity date: the closing Loan reconciliation's, and the Renewal's opening."""
    adjustment_account_id: int | None = Field(default=None, gt=0)
    """Absorbs the closing reconciliation's difference; omitted, the interest expense account."""
    annual_rate: Decimal = Field(ge=Decimal("0"), le=Decimal("100"), max_digits=9, decimal_places=6)
    maturity_date: date
    payment: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=18, decimal_places=2)
    first_payment_date: date
    account: RenewAccount | None = None
    new_account_name: str | None = Field(default=None, min_length=1, max_length=120)
    """The new liability account's name (``account: new``); omitted, the old one's with the maturity date."""
    name: str | None = Field(default=None, min_length=1, max_length=200)
    lender_party_id: int | None = Field(default=None, gt=0)
    interest_account_id: int | None = Field(default=None, gt=0)
    amortization_months: int | None = Field(default=None, gt=0, le=1200)
    compounding: Compounding | None = None
    odd_days_method: OddDaysMethod | None = None
    payment_frequency: PaymentFrequency | None = None
    second_payment_day: int | None = Field(default=None, ge=1, le=31)
    rate_change_policy: RateChangePolicy | None = None
    grace_days: int | None = Field(default=None, ge=0, le=60)


class LoanPayoutIn(BaseModel):
    """``POST /loans/{id}/payout`` (#388): end the Loan early, on or before maturity."""

    payout_date: date
    penalty_amount: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=18, decimal_places=2)
    """A prepayment penalty the lender charged, posted as its own Loan-owned entry on the payout date."""
    penalty_account_id: int | None = Field(default=None, gt=0)
    """The expense account the penalty is charged to; required with ``penalty_amount``."""
    adjustment_account_id: int | None = Field(default=None, gt=0)
    """Absorbs whatever is still owed (or overpaid) when the Loan closes to zero; without it a
    non-zero remaining balance refuses the payout."""

    @model_validator(mode="after")
    def _penalty_has_an_account(self) -> LoanPayoutIn:
        if (self.penalty_amount is None) != (self.penalty_account_id is None):
            raise ValueError("a prepayment penalty needs both its amount and its expense account")
        return self


class LoanReconciliationOut(Audited):
    id: int
    reconciled_on: date
    lender_balance: Decimal
    adjustment_amount: Decimal
    """Change to the balance owed that the adjustment entry made (positive: more owed)."""
    adjustment_account_id: int | None
    adjustment_account_name: str | None = None
    adjustment_entry_id: int | None
    created_at: datetime
    updated_at: datetime


class LoanWarningOut(BaseModel):
    """A live warning (#386), worked out on every read; only its acknowledgement is stored."""

    key: str
    """``<kind>:<ISO date>``, the path segment that acknowledges it."""
    kind: WarningKind
    date: date
    message: str
    information: bool
    """Shown as information (a prepayment) rather than as a problem."""
    acknowledged: bool
    acknowledged_by: str | None = None
    acknowledged_at: datetime | None = None


class LoanRenewalDefaultsOut(BaseModel):
    """What Renew fills in when the request leaves it out, for the Renew form to start from (#387)."""

    maturity_date: date
    """The same term again from the maturity date (the request must still send one)."""
    first_payment_date: date
    """One payment period after the maturity date (the request must still send one)."""
    amortization_months: int
    new_account_name: str


def renewal_account_name(liability_account_name: str, maturity_date: date) -> str:
    """The default name of a Renewal's new liability account."""
    return f"{liability_account_name} from {maturity_date}"[:120]


class LoanOut(Audited):
    id: int
    name: str
    status: LoanStatus
    lender_party_id: int
    lender_name: str
    liability_account_id: int
    liability_account_name: str
    interest_account_id: int
    interest_account_name: str
    start_date: date
    advance_date: date | None
    original_principal: Decimal | None
    interest_adjustment_date: date | None
    interest_adjustment_mode: InterestAdjustmentMode | None
    maturity_date: date
    amortization_months: int
    compounding: Compounding
    odd_days_method: OddDaysMethod
    payment_frequency: PaymentFrequency
    first_payment_date: date
    second_payment_day: int | None
    rate_change_policy: RateChangePolicy
    grace_days: int
    predecessor_loan_id: int | None
    predecessor_loan_name: str | None = None
    renewal_loan_id: int | None = None
    """The Loan that renewed this one (#387), if any."""
    renewal_loan_name: str | None = None
    payout_date: date | None
    current_rate: Decimal | None
    current_payment: Decimal | None
    current_balance: Decimal
    """Balance owed on the liability account (credit positive), counting activity up to today."""
    changes: list[LoanChangeOut]
    reconciliations: list[LoanReconciliationOut]
    warnings: list[LoanWarningOut] = []
    """Live warnings, acknowledged ones included (#386)."""
    warning_count: int = 0
    """Unacknowledged warnings."""
    created_at: datetime
    updated_at: datetime

    @computed_field
    @property
    def renewal_defaults(self) -> LoanRenewalDefaultsOut:
        defaults = renewal_defaults(self.calc_terms())
        return LoanRenewalDefaultsOut(
            maturity_date=defaults.maturity_date,
            first_payment_date=defaults.first_payment_date,
            amortization_months=defaults.amortization_months,
            new_account_name=renewal_account_name(self.liability_account_name, self.maturity_date),
        )

    def calc_terms(self) -> LoanTerms:
        return LoanTerms(
            start_date=self.start_date,
            maturity_date=self.maturity_date,
            amortization_months=self.amortization_months,
            compounding=self.compounding,
            payment_frequency=self.payment_frequency,
            first_payment_date=self.first_payment_date,
            second_payment_day=self.second_payment_day,
            interest_adjustment_date=self.interest_adjustment_date,
            interest_adjustment_mode=self.interest_adjustment_mode,
            odd_days_method=self.odd_days_method,
        )


class LoanListOut(BaseModel):
    loans: list[LoanOut]
    loans_with_warnings: int = 0
    """Loans with unacknowledged warnings, whatever the status filter: the Loans tab badge (#386)."""


class LoanChangeCreate(BaseModel):
    """``POST /loans/{id}/changes`` (#385): a new rate, a new payment, or both, from ``effective_date``.

    A rate without a payment follows the Loan's rate-change policy: ``held`` records no payment
    (the one in effect carries on), ``recalculated`` records the derived payment.
    """

    effective_date: date
    annual_rate: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"), max_digits=9, decimal_places=6)
    payment: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=18, decimal_places=2)

    @model_validator(mode="after")
    def _something(self):
        if self.annual_rate is None and self.payment is None:
            raise ValueError("a Loan change needs an annual_rate, a payment, or both")
        return self


class LoanPatch(BaseModel):
    """``PATCH /loans/{id}`` (#385): correct a Loan's terms. Fields left out are unchanged.

    ``annual_rate`` and ``payment`` correct the opening change. The start date, liability
    account and opening balance belong to the opening Loan reconciliation and can't be patched.
    """

    model_config = {"extra": "forbid"}

    name: str | None = Field(default=None, min_length=1, max_length=200)
    lender_party_id: int | None = Field(default=None, gt=0)
    interest_account_id: int | None = Field(default=None, gt=0)
    advance_date: date | None = None
    original_principal: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=18, decimal_places=2)
    maturity_date: date | None = None
    amortization_months: int | None = Field(default=None, gt=0, le=1200)
    compounding: Compounding | None = None
    odd_days_method: OddDaysMethod | None = None
    payment_frequency: PaymentFrequency | None = None
    first_payment_date: date | None = None
    second_payment_day: int | None = Field(default=None, ge=1, le=31)
    interest_adjustment_mode: InterestAdjustmentMode | None = None
    """Its date is worked out from the first payment date; null clears the interest adjustment."""
    rate_change_policy: RateChangePolicy | None = None
    grace_days: int | None = Field(default=None, ge=0, le=60)
    annual_rate: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"), max_digits=9, decimal_places=6)
    payment: Decimal | None = Field(default=None, gt=Decimal("0"), max_digits=18, decimal_places=2)

    @model_validator(mode="after")
    def _required_stay_set(self):
        nullable = {"advance_date", "original_principal", "second_payment_day", "interest_adjustment_mode"}
        for name in self.model_fields_set - nullable:
            if getattr(self, name) is None:
                raise ValueError(f"{name} can't be cleared")
        return self


ActualRowKind = Literal[
    "payment", "interest_charge", "reconciliation_adjustment", "balance_transfer", "prepayment_penalty", "other",
]


class ActualRowOut(BaseModel):
    """One journal entry on the Loan's account, with the balance owed after it."""

    date: date
    kind: ActualRowKind
    """A Loan-owned entry's kind; otherwise ``payment`` if it lowers the balance owed, else ``other``."""
    entry_id: int
    description: str
    amount: Decimal
    """Change to the balance owed (positive: more owed)."""
    balance: Decimal


class YearInterestOut(BaseModel):
    year: int
    posted_interest: Decimal
    """Interest charges posted in the calendar year."""
    projected_interest: Decimal
    """Interest not yet posted for the year: the projected rows' interest, plus (in the as-of year) the interest built up but unposted. Posted plus this is the expected total for the year."""


class LoanScheduleOut(BaseModel):
    """``GET /loans/{id}/schedule``: what happened up to ``as_of`` (today, within the Loan), then the forecast."""

    loan_id: int
    as_of: date
    actual_rows: list[ActualRowOut]
    unposted_interest: Decimal
    """Interest built up from the last Interest charge to ``as_of``, not yet posted."""
    projected_rows: list[ScheduleRowOut]
    """From ``as_of`` to maturity, starting from the balance owed plus the unposted interest."""
    interest_by_year: list[YearInterestOut]
    balance_at_maturity: Decimal
