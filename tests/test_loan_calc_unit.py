"""Loan calculation module (#380): equivalent rates, standard payments, scheduled dates, projection.

Expected values come from published Canadian mortgage figures (the $100,000 at 6% compounded
semi-annually, 25-year example, $639.81 a month) or from rate identities (an equivalent
periodic rate compounded over a year gives the nominal rate's effective annual rate), never
from recomputing the module's own formula.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from tallybadger.loans.calc import (
    LoanTerms,
    daily_rate,
    interest_charges,
    payments_per_year,
    periodic_rate,
    project_from_latest_actual,
    project_schedule,
    scheduled_payment_dates,
    standard_payment,
)

COMPOUNDINGS = {"monthly": 12, "semi_annual": 2, "annual": 1}
FREQUENCIES = {
    "monthly": 12, "semi_monthly": 24, "fortnightly": 26, "weekly": 52,
    "accelerated_fortnightly": 26, "accelerated_weekly": 52,
}


def _effective_annual(nominal_percent: str, per_year: int) -> Decimal:
    j = Decimal(nominal_percent) / 100
    return (1 + j / per_year) ** per_year - 1


# --- rates ---------------------------------------------------------------------------------


@pytest.mark.parametrize("frequency, expected", list(FREQUENCIES.items()))
def test_payments_per_year(frequency: str, expected: int) -> None:
    assert payments_per_year(frequency) == expected


@pytest.mark.parametrize("compounding", list(COMPOUNDINGS))
@pytest.mark.parametrize("frequency", list(FREQUENCIES))
def test_periodic_rate_compounds_to_the_nominal_rates_effective_annual_rate(compounding, frequency) -> None:
    rate = periodic_rate(Decimal("6"), compounding, frequency)
    effective = (1 + rate) ** FREQUENCIES[frequency] - 1
    assert abs(effective - _effective_annual("6", COMPOUNDINGS[compounding])) < Decimal("1e-20")


@pytest.mark.parametrize("compounding", list(COMPOUNDINGS))
def test_daily_rate_compounds_over_365_days_to_the_effective_annual_rate(compounding) -> None:
    rate = daily_rate(Decimal("4.99"), compounding)
    effective = (1 + rate) ** 365 - 1
    assert abs(effective - _effective_annual("4.99", COMPOUNDINGS[compounding])) < Decimal("1e-20")


def test_known_equivalent_rates() -> None:
    # 6% compounded semi-annually is 0.4938622% a month (Canadian textbook figure).
    assert round(periodic_rate(Decimal("6"), "semi_annual", "monthly"), 9) == Decimal("0.004938622")
    # Monthly compounding with monthly payments is simply j/12.
    assert periodic_rate(Decimal("6"), "monthly", "monthly") == Decimal("0.005")
    # Annual compounding with annual "payments" would be j itself; weekly is the 52nd root.
    assert round(periodic_rate(Decimal("6"), "annual", "weekly"), 9) == Decimal("0.001121184")


# --- standard payments ---------------------------------------------------------------------


def test_standard_monthly_payment_matches_published_canadian_examples() -> None:
    assert standard_payment(Decimal("100000"), Decimal("6"), "semi_annual", "monthly", 300) == Decimal("639.81")
    assert standard_payment(Decimal("200000"), Decimal("5"), "semi_annual", "monthly", 300) == Decimal("1163.21")


def test_accelerated_payments_are_the_monthly_payment_halved_or_quartered() -> None:
    # $639.81 / 2 = 319.905 and / 4 = 159.9525, rounded half up to the cent.
    assert standard_payment(
        Decimal("100000"), Decimal("6"), "semi_annual", "accelerated_fortnightly", 300,
    ) == Decimal("319.91")
    assert standard_payment(
        Decimal("100000"), Decimal("6"), "semi_annual", "accelerated_weekly", 300,
    ) == Decimal("159.95")


def test_non_accelerated_fortnightly_and_weekly_amortize_over_the_same_period() -> None:
    fortnightly = standard_payment(Decimal("100000"), Decimal("6"), "semi_annual", "fortnightly", 300)
    weekly = standard_payment(Decimal("100000"), Decimal("6"), "semi_annual", "weekly", 300)
    semi_monthly = standard_payment(Decimal("100000"), Decimal("6"), "semi_annual", "semi_monthly", 300)
    # Less than the accelerated figure: a year of them pays exactly what 12 monthly payments do, less interest saved.
    assert fortnightly == Decimal("294.90")
    assert weekly == Decimal("147.37")
    assert semi_monthly == Decimal("319.51")


def test_standard_payment_at_zero_rate_is_the_balance_spread_evenly() -> None:
    assert standard_payment(Decimal("1200"), Decimal("0"), "semi_annual", "monthly", 12) == Decimal("100.00")


# --- scheduled dates -----------------------------------------------------------------------


def _terms(**overrides) -> LoanTerms:
    base = dict(
        start_date=date(2026, 1, 1),
        maturity_date=date(2031, 1, 1),
        amortization_months=300,
        compounding="semi_annual",
        payment_frequency="monthly",
        first_payment_date=date(2026, 2, 1),
        second_payment_day=None,
        interest_adjustment_date=None,
        interest_adjustment_mode=None,
    )
    base.update(overrides)
    return LoanTerms(**base)


@pytest.mark.parametrize("anchor, expected", [
    (29, [date(2027, 1, 29), date(2027, 2, 28), date(2027, 3, 29), date(2027, 4, 29)]),
    (30, [date(2027, 1, 30), date(2027, 2, 28), date(2027, 3, 30), date(2027, 4, 30)]),
    (31, [date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31), date(2027, 4, 30)]),
])
def test_monthly_dates_fall_on_the_months_last_day_when_it_has_no_anchor_day(anchor, expected) -> None:
    terms = _terms(first_payment_date=date(2027, 1, anchor))
    assert scheduled_payment_dates(terms, after=date(2026, 12, 31), until=date(2027, 4, 30)) == expected


def test_monthly_dates_on_the_29th_in_a_leap_february() -> None:
    terms = _terms(first_payment_date=date(2028, 1, 29))
    assert scheduled_payment_dates(terms, after=date(2028, 1, 1), until=date(2028, 3, 31)) == [
        date(2028, 1, 29), date(2028, 2, 29), date(2028, 3, 29),
    ]


def test_semi_monthly_dates_use_the_first_payment_day_and_the_second_day() -> None:
    terms = _terms(payment_frequency="semi_monthly", first_payment_date=date(2027, 1, 15), second_payment_day=31)
    assert scheduled_payment_dates(terms, after=date(2026, 12, 31), until=date(2027, 3, 15)) == [
        date(2027, 1, 15), date(2027, 1, 31), date(2027, 2, 15), date(2027, 2, 28),
        date(2027, 3, 15),
    ]


def test_semi_monthly_second_day_can_come_before_the_first_payment_day_in_the_month() -> None:
    terms = _terms(payment_frequency="semi_monthly", first_payment_date=date(2027, 1, 15), second_payment_day=1)
    assert scheduled_payment_dates(terms, after=date(2026, 12, 31), until=date(2027, 3, 1)) == [
        date(2027, 1, 15), date(2027, 2, 1), date(2027, 2, 15), date(2027, 3, 1),
    ]


@pytest.mark.parametrize("frequency, step", [
    ("weekly", 7), ("accelerated_weekly", 7), ("fortnightly", 14), ("accelerated_fortnightly", 14),
])
def test_weekly_and_fortnightly_dates_step_by_7_or_14_days(frequency, step) -> None:
    terms = _terms(payment_frequency=frequency, first_payment_date=date(2027, 1, 29))
    dates = scheduled_payment_dates(terms, after=date(2027, 1, 1), until=date(2027, 3, 31))
    assert dates[0] == date(2027, 1, 29)
    assert all((b - a).days == step for a, b in zip(dates, dates[1:]))
    assert dates[-1] > date(2027, 3, 31).replace(day=31 - step)


def test_dates_are_strictly_after_after_and_never_before_the_first_payment() -> None:
    terms = _terms(first_payment_date=date(2027, 1, 31))
    assert scheduled_payment_dates(terms, after=date(2027, 1, 31), until=date(2027, 3, 31)) == [
        date(2027, 2, 28), date(2027, 3, 31),
    ]
    assert scheduled_payment_dates(terms, after=date(2020, 1, 1), until=date(2027, 1, 31)) == [date(2027, 1, 31)]


# --- projected schedule --------------------------------------------------------------------


def test_projection_reproduces_the_lenders_on_time_schedule_to_the_cent_and_the_balance_at_maturity() -> None:
    # $100,000 at 6% compounded semi-annually, $639.81 a month, five-year term. The lender charges
    # balance x 0.4938622% each month, rounded to the cent.
    terms = _terms(start_date=date(2026, 1, 15), first_payment_date=date(2026, 2, 15), maturity_date=date(2031, 1, 15))
    projection = project_schedule(
        terms, from_date=date(2026, 1, 15), balance=Decimal("100000.00"),
        annual_rate=Decimal("6"), payment=Decimal("639.81"),
    )
    rows = [(r.date, r.payment, r.interest, r.principal, r.balance) for r in projection.rows]
    assert rows[:3] == [
        (date(2026, 2, 15), Decimal("639.81"), Decimal("493.86"), Decimal("145.95"), Decimal("99854.05")),
        (date(2026, 3, 15), Decimal("639.81"), Decimal("493.14"), Decimal("146.67"), Decimal("99707.38")),
        (date(2026, 4, 15), Decimal("639.81"), Decimal("492.42"), Decimal("147.39"), Decimal("99559.99")),
    ]
    assert len(rows) == 60
    assert rows[-2:] == [
        (date(2030, 12, 15), Decimal("639.81"), Decimal("445.59"), Decimal("194.22"), Decimal("90031.65")),
        (date(2031, 1, 15), Decimal("639.81"), Decimal("444.63"), Decimal("195.18"), Decimal("89836.47")),
    ]
    assert projection.balance_at_maturity == Decimal("89836.47")


def test_a_partial_first_period_is_charged_daily() -> None:
    # Ten days into January to February 15th: 36 days at the daily equivalent of 6% semi-annual.
    terms = _terms(start_date=date(2026, 1, 10), first_payment_date=date(2026, 2, 15))
    projection = project_schedule(
        terms, from_date=date(2026, 1, 10), balance=Decimal("100000.00"),
        annual_rate=Decimal("6"), payment=Decimal("639.81"),
    )
    # 100000 x (1.03^(72/365) - 1) = 584.78
    assert projection.rows[0].interest == Decimal("584.78")


def test_the_interest_adjustment_period_is_its_own_interest_only_row() -> None:
    terms = _terms(
        start_date=date(2026, 1, 10), interest_adjustment_date=date(2026, 2, 1),
        interest_adjustment_mode="separate", first_payment_date=date(2026, 3, 1),
    )
    projection = project_schedule(
        terms, from_date=date(2026, 1, 10), balance=Decimal("100000.00"),
        annual_rate=Decimal("6"), payment=Decimal("639.81"),
    )
    adjustment, first = projection.rows[:2]
    # 22 days: 100000 x (1.03^(44/365) - 1) = 356.96
    assert (adjustment.date, adjustment.kind, adjustment.interest, adjustment.payment, adjustment.balance) == (
        date(2026, 2, 1), "interest_adjustment", Decimal("356.96"), Decimal("356.96"), Decimal("100000.00"),
    )
    # From the interest adjustment date the regular cycle runs at the periodic rate.
    assert (first.date, first.interest, first.balance) == (date(2026, 3, 1), Decimal("493.86"), Decimal("99854.05"))


def test_the_last_payment_only_pays_off_what_is_left() -> None:
    terms = _terms(
        start_date=date(2026, 1, 1), first_payment_date=date(2026, 2, 1), maturity_date=date(2027, 1, 1),
        amortization_months=12,
    )
    projection = project_schedule(
        terms, from_date=date(2026, 1, 1), balance=Decimal("1000.00"),
        annual_rate=Decimal("0"), payment=Decimal("300.00"),
    )
    assert [r.payment for r in projection.rows] == [Decimal("300.00")] * 3 + [Decimal("100.00")]
    assert projection.balance_at_maturity == Decimal("0.00")


def test_projection_from_a_date_mid_life_starts_from_that_balance() -> None:
    terms = _terms(start_date=date(2026, 1, 15), first_payment_date=date(2026, 2, 15), maturity_date=date(2026, 6, 15))
    projection = project_schedule(
        terms, from_date=date(2026, 3, 15), balance=Decimal("99707.38"),
        annual_rate=Decimal("6"), payment=Decimal("639.81"),
    )
    assert [(r.date, r.interest, r.balance) for r in projection.rows] == [
        (date(2026, 4, 15), Decimal("492.42"), Decimal("99559.99")),
        (date(2026, 5, 15), Decimal("491.69"), Decimal("99411.87")),
        (date(2026, 6, 15), Decimal("490.96"), Decimal("99263.02")),
    ]
    assert projection.balance_at_maturity == Decimal("99263.02")


def test_projection_after_a_reconciliation_starts_from_the_reconciled_balance() -> None:
    # Reconciled on 2026-03-15 at the lender's 99,732.38 (the books said 99,707.38). Activity on
    # or before the reconciliation is already in the lender's figure.
    terms = _terms(start_date=date(2026, 1, 15), first_payment_date=date(2026, 2, 15), maturity_date=date(2026, 5, 15))
    projection = project_from_latest_actual(
        terms, reconciled_on=date(2026, 3, 15), lender_balance=Decimal("99732.38"),
        activity=[(date(2026, 2, 15), Decimal("-146.00")), (date(2026, 3, 15), Decimal("-146.67"))],
        as_of=date(2026, 3, 20), annual_rate=Decimal("6"), payment=Decimal("639.81"),
    )
    # 99,732.38 x 0.4938622% = 492.54.
    assert [(r.date, r.interest, r.balance) for r in projection.rows] == [
        (date(2026, 4, 15), Decimal("492.54"), Decimal("99585.11")),
        (date(2026, 5, 15), Decimal("491.81"), Decimal("99437.11")),
    ]


def test_projection_after_a_reconciliation_follows_the_actual_activity_since_up_to_as_of() -> None:
    terms = _terms(start_date=date(2026, 1, 15), first_payment_date=date(2026, 2, 15), maturity_date=date(2026, 5, 15))
    projection = project_from_latest_actual(
        terms, reconciled_on=date(2026, 3, 15), lender_balance=Decimal("99732.38"),
        # April's charge and payment, then a payment after as_of that hasn't happened yet.
        activity=[
            (date(2026, 4, 15), Decimal("492.54")), (date(2026, 4, 15), Decimal("-639.81")),
            (date(2026, 5, 15), Decimal("-5000.00")),
        ],
        as_of=date(2026, 4, 20), annual_rate=Decimal("6"), payment=Decimal("639.81"),
    )
    assert [(r.date, r.interest, r.balance) for r in projection.rows] == [
        (date(2026, 5, 15), Decimal("491.81"), Decimal("99437.11")),
    ]


# --- Interest charges from actual activity (#381) ------------------------------------------
#
# Activity is the change to the balance owed on a date (payments negative). Expected daily-basis
# figures are worked by hand from the spec's formula: the daily equivalent of 6% compounded
# semi-annually is 1.03^(2/365) - 1, so a balance held for n days earns balance x (1.03^(2n/365) - 1).


def _elm_terms(**overrides) -> LoanTerms:
    return _terms(
        start_date=date(2026, 1, 15), first_payment_date=date(2026, 2, 15), maturity_date=date(2031, 1, 15),
        **overrides,
    )


SIX = [(date(2026, 1, 15), Decimal("6"))]


def _on_time_payments(terms: LoanTerms, until: date, amount: str = "639.81") -> list[tuple[date, Decimal]]:
    return [(d, -Decimal(amount)) for d in scheduled_payment_dates(terms, after=terms.start_date, until=until)]


def test_an_on_time_history_reproduces_the_lenders_schedule_interest_to_the_cent() -> None:
    terms = _elm_terms()
    charges = interest_charges(
        terms, since=date(2026, 1, 15), balance=Decimal("100000.00"),
        activity=_on_time_payments(terms, date(2031, 1, 15)), rates=SIX, until=date(2031, 1, 15),
    )
    assert len(charges) == 60
    assert [(c.date, c.amount) for c in charges[:3]] == [
        (date(2026, 2, 15), Decimal("493.86")),
        (date(2026, 3, 15), Decimal("493.14")),
        (date(2026, 4, 15), Decimal("492.42")),
    ]
    assert [(c.date, c.amount) for c in charges[-2:]] == [
        (date(2030, 12, 15), Decimal("445.59")),
        (date(2031, 1, 15), Decimal("444.63")),
    ]


def test_charges_stop_at_until_and_are_worked_out_before_activity_on_their_own_date() -> None:
    terms = _elm_terms()
    charges = interest_charges(
        terms, since=date(2026, 1, 15), balance=Decimal("100000.00"),
        activity=[(date(2026, 2, 15), Decimal("-50000.00"))], rates=SIX, until=date(2026, 3, 14),
    )
    # The payment on February 15th doesn't reduce February 15th's charge.
    assert [(c.date, c.amount) for c in charges] == [(date(2026, 2, 15), Decimal("493.86"))]


def _march_and_april(activity: list[tuple[date, Decimal]]) -> list[tuple[date, Decimal]]:
    """Charges to April 15th after an on-time February payment and the given March activity."""
    terms = _elm_terms()
    charges = interest_charges(
        terms, since=date(2026, 1, 15), balance=Decimal("100000.00"),
        activity=[(date(2026, 2, 15), Decimal("-639.81")), *activity], rates=SIX, until=date(2026, 4, 15),
    )
    return [(c.date, c.amount) for c in charges[1:]]


def test_a_late_payment_charges_the_next_period_daily_over_each_balance() -> None:
    # March's payment arrives on the 20th: March 15th's charge is still a whole quiet period;
    # April's runs 5 days at 100347.19 and 26 days at 99707.38.
    assert _march_and_april([(date(2026, 3, 20), Decimal("-639.81"))]) == [
        (date(2026, 3, 15), Decimal("493.14")),
        (date(2026, 4, 15), Decimal("502.06")),
    ]


def test_a_double_up_partway_through_a_period_falls_back_to_the_daily_basis() -> None:
    # An extra payment on March 1st: 14 days at 99854.05, then 14 days at 99214.24.
    charges = _march_and_april([(date(2026, 3, 1), Decimal("-639.81")), (date(2026, 3, 15), Decimal("-639.81"))])
    assert charges[0] == (date(2026, 3, 15), Decimal("451.90"))


def test_a_lump_sum_partway_through_a_period_falls_back_to_the_daily_basis() -> None:
    charges = _march_and_april([(date(2026, 3, 1), Decimal("-10000.00")), (date(2026, 3, 15), Decimal("-639.81"))])
    assert charges[0] == (date(2026, 3, 15), Decimal("430.66"))


def test_a_missed_payment_leaves_a_quiet_period_charged_at_the_periodic_rate_on_the_higher_balance() -> None:
    assert _march_and_april([]) == [
        (date(2026, 3, 15), Decimal("493.14")),
        (date(2026, 4, 15), Decimal("495.58")),
    ]


def test_the_interest_adjustment_period_is_one_charge_dated_the_interest_adjustment_date() -> None:
    terms = _terms(
        start_date=date(2026, 1, 10), interest_adjustment_date=date(2026, 2, 1),
        interest_adjustment_mode="separate", first_payment_date=date(2026, 3, 1),
    )
    charges = interest_charges(
        terms, since=date(2026, 1, 10), balance=Decimal("100000.00"),
        activity=[(date(2026, 2, 1), Decimal("-356.96"))], rates=[(date(2026, 1, 10), Decimal("6"))],
        until=date(2026, 3, 1),
    )
    # 22 days from the advance on the daily basis; then the regular cycle at the periodic rate.
    assert [(c.date, c.amount) for c in charges] == [
        (date(2026, 2, 1), Decimal("356.96")),
        (date(2026, 3, 1), Decimal("493.86")),
    ]


def test_an_extra_charge_date_splits_the_period_and_the_next_charge_covers_only_the_days_after_it() -> None:
    terms = _elm_terms()
    charges = interest_charges(
        terms, since=date(2026, 1, 15), balance=Decimal("100000.00"), rates=SIX,
        activity=[(date(2026, 2, 15), Decimal("-639.81"))], until=date(2026, 3, 15),
        extra_dates=[date(2026, 3, 1)],
    )
    # 14 days on 99854.05 to March 1st; then 14 days on that plus March 1st's charge.
    first = Decimal("226.68")
    assert [(c.date, c.amount) for c in charges] == [
        (date(2026, 2, 15), Decimal("493.86")),
        (date(2026, 3, 1), first),
        (date(2026, 3, 15), Decimal("227.19")),
    ]


def test_an_on_demand_charge_and_the_next_regular_charge_together_are_the_whole_period_on_the_daily_basis() -> None:
    # A month-end on-demand charge on February 28th, partway through February 15th to March 15th.
    terms = _elm_terms()
    charges = interest_charges(
        terms, since=date(2026, 1, 15), balance=Decimal("100000.00"), rates=SIX,
        activity=[(date(2026, 2, 15), Decimal("-639.81"))], until=date(2026, 3, 15),
        extra_dates=[date(2026, 2, 28)],
    )
    assert [c.date for c in charges] == [date(2026, 2, 15), date(2026, 2, 28), date(2026, 3, 15)]
    on_demand, regular = charges[1].amount, charges[2].amount
    # 13 days, then 15 days: the 28 days on 99854.05 at 6% compounded semi-annually, worked
    # independently as 99854.05 x (1.03^(2/365))^28 - 1) = 453.8714..., with nothing counted twice.
    assert on_demand + regular == Decimal("453.87")
    assert (on_demand, regular) == (Decimal("210.47"), Decimal("243.40"))
