"""Loan calculation (#378, ADR-0007): pure functions, no database.

Rates are nominal annual percentages (``Decimal("4.99")`` is 4.99%). The equivalent periodic
rate for ``f`` payments a year from nominal rate ``j`` compounded ``m`` times a year is
``(1 + j/m)^(m/f) - 1``; the equivalent daily rate uses ``f = 365`` (365-day years; other
day counts are #379). Interest is rounded to the cent, half up; standard payments are rounded
up to the next cent, so they always repay the balance within the amortization period.

An interest period that is exactly one scheduled period is charged ``balance x periodic``.
Any other interval (a partial first period, the interest adjustment period, a period with
off-schedule activity) is an odd-days interval, charged by the Loan's odd-days method on the
effective annual rate ``e = (1 + j/m)^m - 1``:

- ``simple``: ``balance x e x days / 365``
- ``compound``: ``balance x ((1 + e)^(days / 365) - 1)``, i.e. ``balance x ((1 + daily)^days - 1)``
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, localcontext
from typing import Literal, get_args

from tallybadger.ledger.schedule import add_months, safe_day

Compounding = Literal["monthly", "semi_annual", "annual"]
PaymentFrequency = Literal[
    "monthly", "semi_monthly", "fortnightly", "weekly", "accelerated_fortnightly", "accelerated_weekly",
]
InterestAdjustmentMode = Literal["separate", "deducted_from_advance"]
OddDaysMethod = Literal["simple", "compound"]
RowKind = Literal["payment", "interest_adjustment"]

COMPOUNDINGS: tuple[str, ...] = get_args(Compounding)
PAYMENT_FREQUENCIES: tuple[str, ...] = get_args(PaymentFrequency)
ODD_DAYS_METHODS: tuple[str, ...] = get_args(OddDaysMethod)

_COMPOUNDS_PER_YEAR: dict[str, int] = {"monthly": 12, "semi_annual": 2, "annual": 1}
_PAYMENTS_PER_YEAR: dict[str, int] = {
    "monthly": 12, "semi_monthly": 24, "fortnightly": 26, "weekly": 52,
    "accelerated_fortnightly": 26, "accelerated_weekly": 52,
}
# Accelerated payments are the monthly payment divided by this.
_ACCELERATED_DIVISOR: dict[str, int] = {"accelerated_fortnightly": 2, "accelerated_weekly": 4}
_STEP_DAYS: dict[str, int] = {"weekly": 7, "accelerated_weekly": 7, "fortnightly": 14, "accelerated_fortnightly": 14}

CENT = Decimal("0.01")
_PRECISION = 40
DAYS_PER_YEAR = 365


def to_cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _payment_cents(value: Decimal) -> Decimal:
    """A payment rounded up to the next cent: rounding down would leave the Loan short at the end."""
    return value.quantize(CENT, rounding=ROUND_CEILING)


def payments_per_year(frequency: str) -> int:
    return _PAYMENTS_PER_YEAR[frequency]


def _equivalent_rate(annual_rate: Decimal, compounding: str, periods_per_year: int) -> Decimal:
    m = _COMPOUNDS_PER_YEAR[compounding]
    with localcontext() as ctx:
        ctx.prec = _PRECISION
        base = 1 + Decimal(annual_rate) / 100 / m
        if m % periods_per_year == 0:
            # An integral exponent is exact (e.g. monthly compounding, monthly payments).
            return +(base ** (m // periods_per_year) - 1)
        return +(base ** (Decimal(m) / Decimal(periods_per_year)) - 1)


def periodic_rate(annual_rate: Decimal, compounding: str, frequency: str) -> Decimal:
    """The rate per payment period equivalent to ``annual_rate`` compounded ``compounding``."""
    return _equivalent_rate(annual_rate, compounding, payments_per_year(frequency))


def daily_rate(annual_rate: Decimal, compounding: str) -> Decimal:
    """The rate per day (365-day year) equivalent to ``annual_rate`` compounded ``compounding``."""
    return _equivalent_rate(annual_rate, compounding, DAYS_PER_YEAR)


def _level_payment(balance: Decimal, rate: Decimal, periods: int) -> Decimal:
    if periods < 1:
        return _payment_cents(balance)
    with localcontext() as ctx:
        ctx.prec = _PRECISION
        if rate == 0:
            return _payment_cents(balance / periods)
        return _payment_cents(balance * rate / (1 - (1 + rate) ** -periods))


def standard_payment(
    balance: Decimal, annual_rate: Decimal, compounding: str, frequency: str, amortization_months: int,
) -> Decimal:
    """The level payment that repays ``balance`` over ``amortization_months``.

    Accelerated frequencies pay the monthly payment / 2 (fortnightly) or / 4 (weekly).
    """
    divisor = _ACCELERATED_DIVISOR.get(frequency)
    if divisor is not None:
        monthly = standard_payment(balance, annual_rate, compounding, "monthly", amortization_months)
        return _payment_cents(monthly / divisor)
    periods = round(Decimal(amortization_months) * payments_per_year(frequency) / 12)
    return _level_payment(Decimal(balance), periodic_rate(annual_rate, compounding, frequency), periods)


def interest_over_days(
    balance: Decimal, annual_rate: Decimal, compounding: str, days: int, method: OddDaysMethod = "simple",
) -> Decimal:
    """Interest on a constant ``balance`` for an odd ``days`` days by ``method``, unrounded.

    ``simple`` charges the effective annual rate pro rata over a 365-day year; ``compound``
    compounds it over the days (the equivalent daily rate, compounded daily).
    """
    if days <= 0:
        return Decimal(0)
    with localcontext() as ctx:
        ctx.prec = _PRECISION
        if method == "simple":
            effective = _equivalent_rate(annual_rate, compounding, 1)
            return balance * effective * days / DAYS_PER_YEAR
        return balance * ((1 + daily_rate(annual_rate, compounding)) ** days - 1)


# --- scheduled dates -----------------------------------------------------------------------


@dataclass(frozen=True)
class LoanTerms:
    """What the calculation needs of a Loan's terms."""

    start_date: date
    maturity_date: date
    amortization_months: int
    compounding: str
    payment_frequency: str
    first_payment_date: date
    second_payment_day: int | None = None
    interest_adjustment_date: date | None = None
    interest_adjustment_mode: str | None = None
    odd_days_method: OddDaysMethod = "simple"


def _semi_monthly_days(terms: LoanTerms) -> tuple[int, int]:
    if terms.second_payment_day is None:
        raise ValueError("semi-monthly payments need a second payment day")
    return terms.first_payment_date.day, terms.second_payment_day


def _month_after(year: int, month: int, n: int = 1) -> tuple[int, int]:
    index = year * 12 + (month - 1) + n
    return index // 12, index % 12 + 1


def _all_dates_from(terms: LoanTerms, first: date) -> Iterator[date]:
    """Every scheduled date on or after ``first`` (unbounded; the sequence extends before the first payment too)."""
    anchor = terms.first_payment_date
    frequency = terms.payment_frequency
    if frequency == "monthly":
        # Count whole months from the first payment so the anchor day survives short months.
        n = (first.year - anchor.year) * 12 + (first.month - anchor.month) - 1
        while True:
            value = add_months(anchor, n, anchor_day=anchor.day)
            if value >= first:
                yield value
            n += 1
    elif frequency == "semi_monthly":
        days = sorted(set(_semi_monthly_days(terms)))
        year, month = _month_after(first.year, first.month, -1)
        while True:
            for day in days:
                value = safe_day(year, month, day)
                if value >= first:
                    yield value
            year, month = _month_after(year, month)
    else:
        step = _STEP_DAYS[frequency]
        offset = (first - anchor).days
        k = -(-offset // step)  # ceiling division: first multiple of step on or after ``first``
        value = anchor + timedelta(days=k * step)
        while True:
            yield value
            value += timedelta(days=step)


def scheduled_payment_dates(terms: LoanTerms, *, after: date, until: date) -> list[date]:
    """Scheduled payment dates strictly after ``after`` and on or before ``until``, from the first payment on.

    Days a month doesn't have fall on its last day; there's no business-day adjustment.
    """
    first = max(after + timedelta(days=1), terms.first_payment_date)
    dates: list[date] = []
    for value in _all_dates_from(terms, first):
        if value > until:
            break
        dates.append(value)
    return dates


def period_start(terms: LoanTerms, scheduled: date) -> date:
    """The scheduled date one period before ``scheduled`` (before the first payment, the period it would start)."""
    previous = None
    # The longest period is a month, at most 31 days.
    for value in _all_dates_from(terms, scheduled - timedelta(days=31)):
        if value >= scheduled:
            break
        previous = value
    assert previous is not None
    return previous


# --- projection ----------------------------------------------------------------------------


@dataclass(frozen=True)
class ScheduleRow:
    date: date
    kind: RowKind
    payment: Decimal
    interest: Decimal
    principal: Decimal
    balance: Decimal


@dataclass(frozen=True)
class LoanChange:
    """A dated rate change, payment change, or both (#385).

    Days from ``effective_date`` on use ``annual_rate``; scheduled payments from it on use
    ``payment``. A rate change without a payment follows the Loan's rate-change policy.
    """

    effective_date: date
    annual_rate: Decimal | None = None
    payment: Decimal | None = None


RateChangePolicy = Literal["held", "recalculated"]


@dataclass(frozen=True)
class Projection:
    rows: list[ScheduleRow]
    balance_at_maturity: Decimal
    changes: list[LoanChange] = field(default_factory=list)
    """The changes applied after ``from_date``, a recalculated payment filled in where the policy derived one."""


def whole_months(start: date, end: date) -> int:
    """Whole calendar months from ``start`` to ``end`` (a month from the 31st ends on a shorter month's last day)."""
    elapsed = (end.year - start.year) * 12 + (end.month - start.month)
    if add_months(start, elapsed, anchor_day=start.day) > end:
        elapsed -= 1
    return elapsed


def remaining_amortization_months(terms: LoanTerms, on: date) -> int:
    """Months of the amortization period left on ``on``: whole months since the start date are used up."""
    return max(terms.amortization_months - max(whole_months(terms.start_date, on), 0), 1)


@dataclass(frozen=True)
class RenewalDefaults:
    maturity_date: date
    first_payment_date: date
    amortization_months: int


def renewal_defaults(terms: LoanTerms) -> RenewalDefaults:
    """What a Renewal of this Loan starts from (#387): the same term again, the first payment one
    period after maturity, over the amortization left at maturity."""
    maturity = terms.maturity_date
    term = max(1, whole_months(terms.start_date, maturity))
    step = _STEP_DAYS.get(terms.payment_frequency)
    return RenewalDefaults(
        maturity_date=add_months(maturity, term, anchor_day=maturity.day),
        first_payment_date=(
            maturity + timedelta(days=step) if step else add_months(maturity, 1, anchor_day=maturity.day)
        ),
        amortization_months=remaining_amortization_months(terms, maturity),
    )


def recalculated_payment(terms: LoanTerms, *, on: date, balance: Decimal, annual_rate: Decimal) -> Decimal:
    """The payment that repays ``balance`` owed going into ``on`` over the amortization left then."""
    return standard_payment(
        balance, annual_rate, terms.compounding, terms.payment_frequency,
        remaining_amortization_months(terms, on),
    )


def period_interest(
    terms: LoanTerms, balance: Decimal, annual_rate: Decimal, *, since: date, on: date,
) -> Decimal:
    """Interest charged on ``on`` for ``balance`` held since ``since``, rounded to the cent.

    Exactly one scheduled period ending on a scheduled date is charged at the periodic rate;
    anything else at the daily rate over the actual days.
    """
    return interest_charge(terms, since=since, on=on, balance=balance, activity=(), rates=[(since, annual_rate)])


def _is_scheduled(terms: LoanTerms, value: date) -> bool:
    return scheduled_payment_dates(terms, after=value - timedelta(days=1), until=value) == [value]


def project_schedule(
    terms: LoanTerms,
    *,
    from_date: date,
    balance: Decimal,
    annual_rate: Decimal,
    payment: Decimal,
    changes: Iterable[LoanChange] = (),
    policy: RateChangePolicy = "held",
) -> Projection:
    """The projected Amortization schedule from ``balance`` at the end of ``from_date`` to maturity.

    ``annual_rate`` and ``payment`` are in effect at ``from_date``; ``changes`` dated after it
    apply from their dates (earlier ones are ignored: they are already in the rate and payment).
    A rate change without a payment keeps the payment under ``held`` and, under
    ``recalculated``, derives the payment that repays the balance owed going into its date over
    the amortization left (``recalculated_payment``). Every scheduled payment is assumed on time
    (the last one only pays off what is left). An interest adjustment date after ``from_date``
    adds an interest-only row.
    """
    pending = sorted((c for c in changes if c.effective_date > from_date), key=lambda c: c.effective_date)
    rates = [(from_date, Decimal(annual_rate))]
    rates += [(c.effective_date, Decimal(c.annual_rate)) for c in pending if c.annual_rate is not None]
    applied: list[LoanChange] = []
    rows: list[ScheduleRow] = []
    balance = to_cents(Decimal(balance))
    payment = Decimal(payment)
    since = from_date

    def interest(on: date) -> Decimal:
        return interest_charge(terms, since=since, on=on, balance=balance, activity=(), rates=rates)

    iad = terms.interest_adjustment_date
    if iad is not None and from_date < iad <= terms.maturity_date:
        charged = interest(iad)
        rows.append(ScheduleRow(iad, "interest_adjustment", charged, charged, Decimal("0.00"), balance))
        since = iad

    for due in scheduled_payment_dates(terms, after=since, until=terms.maturity_date):
        if balance <= 0:
            break
        charged = interest(due)
        while pending and pending[0].effective_date <= due:
            change = pending.pop(0)
            if change.payment is not None:
                payment = Decimal(change.payment)
            elif policy == "recalculated":
                # Owed going into the change's date: no payment since ``since`` has moved it.
                payment = recalculated_payment(
                    terms, on=change.effective_date, balance=balance, annual_rate=change.annual_rate,
                )
                change = replace(change, payment=payment)
            applied.append(change)
        paid = min(payment, balance + charged)
        principal = paid - charged
        balance = balance - principal
        rows.append(ScheduleRow(due, "payment", to_cents(paid), charged, to_cents(principal), to_cents(balance)))
        since = due
    applied += pending  # after maturity or payoff: nothing left to apply them to
    return Projection(rows=rows, balance_at_maturity=to_cents(balance), changes=applied)


# --- Interest charges from actual activity (#381) ------------------------------------------


@dataclass(frozen=True)
class InterestCharge:
    date: date
    amount: Decimal


def _rate_on(rates: Sequence[tuple[date, Decimal]], day: date) -> Decimal:
    """The nominal annual rate in effect on ``day``: the latest change effective on or before it."""
    current = None
    for effective, rate in rates:
        if effective > day:
            break
        current = rate
    if current is None:
        raise ValueError(f"no rate in effect on {day}")
    return Decimal(current)


def charge_dates(terms: LoanTerms, *, after: date, until: date, extra_dates: Iterable[date] = ()) -> list[date]:
    """The dates Interest charges fall on, strictly after ``after`` and on or before ``until``.

    The interest adjustment date, every scheduled payment date, and any ``extra_dates`` (an
    on-demand charge's date, say).
    """
    dates = set(scheduled_payment_dates(terms, after=after, until=until))
    iad = terms.interest_adjustment_date
    if iad is not None and after < iad <= until:
        dates.add(iad)
    dates.update(d for d in extra_dates if after < d <= until)
    return sorted(dates)


def interest_charge(
    terms: LoanTerms,
    *,
    since: date,
    on: date,
    balance: Decimal,
    activity: Sequence[tuple[date, Decimal]],
    rates: Sequence[tuple[date, Decimal]],
) -> Decimal:
    """The Interest charge dated ``on`` for the interval from ``since``, rounded to the cent half up.

    ``balance`` is owed at the end of ``since``; ``activity`` (date, change to the balance owed)
    strictly inside the interval moves it. Activity on ``on`` itself doesn't count. Exactly one
    scheduled period with no activity or rate change strictly inside it is charged at the
    periodic rate; anything else is the sum over each run of days at one balance and rate of
    ``balance x ((1 + daily)^days - 1)``. A balance at or below zero earns nothing.
    """
    if on <= since:
        return Decimal("0.00")
    inside = sorted((d, Decimal(a)) for d, a in activity if since < d < on)
    rate_breaks = [d for d, _ in rates if since < d < on]
    with localcontext() as ctx:
        ctx.prec = _PRECISION
        if (
            not inside and not rate_breaks and on >= terms.first_payment_date
            and _is_scheduled(terms, on) and period_start(terms, on) == since
        ):
            if balance <= 0:
                return Decimal("0.00")
            rate = periodic_rate(_rate_on(rates, since), terms.compounding, terms.payment_frequency)
            return to_cents(balance * rate)
        breaks = sorted({since, on, *(d for d, _ in inside), *rate_breaks})
        total = Decimal(0)
        running = Decimal(balance)
        for start, end in zip(breaks, breaks[1:]):
            running += sum((a for d, a in inside if d == start), Decimal(0))
            if running > 0:
                total += interest_over_days(
                    running, _rate_on(rates, start), terms.compounding, (end - start).days, terms.odd_days_method,
                )
        return to_cents(total)


def interest_charges(
    terms: LoanTerms,
    *,
    since: date,
    balance: Decimal,
    until: date,
    rates: Sequence[tuple[date, Decimal]],
    activity: Sequence[tuple[date, Decimal]] = (),
    extra_dates: Iterable[date] = (),
) -> list[InterestCharge]:
    """Every Interest charge due after ``since`` up to ``until``, each compounding into the next.

    ``since`` is the previous charge's date (or the start date or latest Loan reconciliation),
    ``balance`` what is owed at the end of it, ``activity`` the account's other dated changes to
    the balance owed after it (payments negative), ``rates`` the (effective date, nominal annual
    rate) changes in date order. Charges of zero are left out.
    """
    charges: list[InterestCharge] = []
    balance = Decimal(balance)
    previous = since
    for on in charge_dates(terms, after=since, until=until, extra_dates=extra_dates):
        amount = interest_charge(terms, since=previous, on=on, balance=balance, activity=activity, rates=rates)
        balance += sum((Decimal(a) for d, a in activity if previous < d <= on), Decimal(0)) + amount
        if amount != 0:
            charges.append(InterestCharge(on, amount))
        previous = on
    return charges


def unposted_interest(
    terms: LoanTerms,
    *,
    since: date,
    balance: Decimal,
    on: date,
    rates: Sequence[tuple[date, Decimal]],
    activity: Sequence[tuple[date, Decimal]] = (),
) -> Decimal:
    """Interest built up from the last Interest charge (``since``) to the end of ``on``, not yet posted.

    What the charges due after ``since`` plus an on-demand charge on ``on`` would come to:
    scheduled charges in between compound into the rest, as they would when posted.
    """
    charges = interest_charges(
        terms, since=since, balance=balance, until=on, rates=rates, activity=activity, extra_dates=[on],
    )
    return sum((c.amount for c in charges), Decimal("0.00"))
