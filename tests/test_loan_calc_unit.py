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
    LoanChange,
    LoanTerms,
    daily_rate,
    interest_charges,
    payments_per_year,
    period_start,
    periodic_rate,
    project_schedule,
    renewal_defaults,
    scheduled_payment_dates,
    standard_payment,
    unposted_interest,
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
    # $639.81 / 2 = 319.905 and / 4 = 159.9525, rounded up to the next cent.
    assert standard_payment(
        Decimal("100000"), Decimal("6"), "semi_annual", "accelerated_fortnightly", 300,
    ) == Decimal("319.91")
    assert standard_payment(
        Decimal("100000"), Decimal("6"), "semi_annual", "accelerated_weekly", 300,
    ) == Decimal("159.96")


def test_non_accelerated_fortnightly_and_weekly_amortize_over_the_same_period() -> None:
    fortnightly = standard_payment(Decimal("100000"), Decimal("6"), "semi_annual", "fortnightly", 300)
    weekly = standard_payment(Decimal("100000"), Decimal("6"), "semi_annual", "weekly", 300)
    semi_monthly = standard_payment(Decimal("100000"), Decimal("6"), "semi_annual", "semi_monthly", 300)
    # Less than the accelerated figure: a year of them pays exactly what 12 monthly payments do, less interest saved.
    assert fortnightly == Decimal("294.91")
    assert weekly == Decimal("147.37")
    assert semi_monthly == Decimal("319.51")


def test_standard_payments_round_up_to_the_next_cent_so_the_loan_is_repaid_within_its_amortization() -> None:
    # The level payment is $294.9037... a fortnight and $147.3680... a week: rounding to the
    # nearest cent would fall short of repaying the balance over the amortization period.
    assert standard_payment(Decimal("100000"), Decimal("6"), "semi_annual", "fortnightly", 300) == Decimal("294.91")
    assert standard_payment(Decimal("100000"), Decimal("6"), "semi_annual", "weekly", 300) == Decimal("147.37")
    # Already a whole number of cents: nothing to round.
    assert standard_payment(Decimal("1200"), Decimal("0"), "semi_annual", "monthly", 12) == Decimal("100.00")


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
        # The daily-basis expectations below are worked out with the compounding odd-days
        # formula; the simple one has its own tests.
        odd_days_method="compound",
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


# --- rate and payment changes (#385) -------------------------------------------------------
#
# The Elm St Loan changes to 7% from March 15th. Days from the effective date on use the new
# rate, and payments from it on use the new payment, so the March 15th charge (for the days
# before it) is still at 6%. The periodic equivalent of 7% compounded semi-annually is
# 1.035^(1/6) - 1 = 0.5750039%.

SEVEN_FROM_MARCH = LoanChange(date(2026, 3, 15), annual_rate=Decimal("7"))


def _elm_projection(changes, policy):
    return project_schedule(
        _elm_terms(), from_date=date(2026, 1, 15), balance=Decimal("100000.00"),
        annual_rate=Decimal("6"), payment=Decimal("639.81"), changes=changes, policy=policy,
    )


def _rows(projection, count=3):
    return [(r.date, r.payment, r.interest, r.balance) for r in projection.rows[:count]]


def test_a_held_rate_change_keeps_the_payment_and_charges_the_new_rate_from_its_date() -> None:
    projection = _elm_projection([SEVEN_FROM_MARCH], "held")
    assert _rows(projection) == [
        (date(2026, 2, 15), Decimal("639.81"), Decimal("493.86"), Decimal("99854.05")),
        (date(2026, 3, 15), Decimal("639.81"), Decimal("493.14"), Decimal("99707.38")),
        # 99707.38 x 0.5750039% = 573.32
        (date(2026, 4, 15), Decimal("639.81"), Decimal("573.32"), Decimal("99640.89")),
    ]
    assert projection.changes == [SEVEN_FROM_MARCH]


def test_a_recalculated_rate_change_derives_the_payment_that_keeps_the_remaining_amortization() -> None:
    projection = _elm_projection([SEVEN_FROM_MARCH], "recalculated")
    # 99854.05 owed going into March 15th, 298 of the 300 months left: the level payment at
    # 0.5750039% a month is 99854.05 x r / (1 - (1 + r)^-298) = 701.16.
    assert _rows(projection) == [
        (date(2026, 2, 15), Decimal("639.81"), Decimal("493.86"), Decimal("99854.05")),
        (date(2026, 3, 15), Decimal("701.16"), Decimal("493.14"), Decimal("99646.03")),
        (date(2026, 4, 15), Decimal("701.16"), Decimal("572.97"), Decimal("99517.84")),
    ]
    assert projection.changes == [LoanChange(date(2026, 3, 15), Decimal("7"), Decimal("701.16"))]


def test_an_explicit_payment_with_a_rate_change_overrides_the_policy() -> None:
    change = LoanChange(date(2026, 3, 15), annual_rate=Decimal("7"), payment=Decimal("700.00"))
    projection = _elm_projection([change], "recalculated")
    assert [r.payment for r in projection.rows[:3]] == [Decimal("639.81"), Decimal("700.00"), Decimal("700.00")]
    assert projection.rows[2].interest == Decimal("572.98")  # (99854.05 + 493.14 - 700.00) x 0.5750039%


def test_a_payment_only_change_keeps_the_rate() -> None:
    change = LoanChange(date(2026, 3, 15), payment=Decimal("650.00"))
    projection = _elm_projection([change], "recalculated")
    assert _rows(projection) == [
        (date(2026, 2, 15), Decimal("639.81"), Decimal("493.86"), Decimal("99854.05")),
        (date(2026, 3, 15), Decimal("650.00"), Decimal("493.14"), Decimal("99697.19")),
        (date(2026, 4, 15), Decimal("650.00"), Decimal("492.37"), Decimal("99539.56")),
    ]


def test_changes_on_or_before_the_projection_start_are_already_in_its_rate_and_payment() -> None:
    projection = project_schedule(
        _elm_terms(), from_date=date(2026, 3, 15), balance=Decimal("99707.38"),
        annual_rate=Decimal("7"), payment=Decimal("639.81"),
        changes=[SEVEN_FROM_MARCH], policy="recalculated",
    )
    assert _rows(projection, 1) == [(date(2026, 4, 15), Decimal("639.81"), Decimal("573.32"), Decimal("99640.89"))]


@pytest.mark.parametrize("policy", ["held", "recalculated"])
def test_charges_after_a_rate_change_follow_the_actual_payments_whatever_the_policy(policy) -> None:
    # Charges come from the account's activity, so the policy only shows through the payments made.
    terms = _elm_terms()
    charges = interest_charges(
        terms, since=date(2026, 1, 15), balance=Decimal("100000.00"),
        rates=[*SIX, (date(2026, 3, 15), Decimal("7"))],
        activity=_on_time_payments(terms, date(2026, 4, 15)), until=date(2026, 4, 15),
    )
    assert [(c.date, c.amount) for c in charges] == [
        (date(2026, 2, 15), Decimal("493.86")),
        (date(2026, 3, 15), Decimal("493.14")),
        (date(2026, 4, 15), Decimal("573.32")),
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


# --- unposted interest (#384) -----------------------------------------------------------------


def test_unposted_interest_between_charges_is_the_daily_interest_since_the_last_charge() -> None:
    # 14 days on 100000 at the daily equivalent of 6% semi-annual: 100000 x (1.03^(28/365) - 1).
    assert unposted_interest(
        _elm_terms(), since=date(2026, 2, 15), balance=Decimal("100000.00"), on=date(2026, 3, 1), rates=SIX,
    ) == Decimal("227.01")


def test_unposted_interest_runs_at_each_balance_after_activity_since_the_last_charge() -> None:
    # 14 days on 100000, then 9 days on 99360.19 after a payment on March 1st.
    assert unposted_interest(
        _elm_terms(), since=date(2026, 2, 15), balance=Decimal("100000.00"), on=date(2026, 3, 10), rates=SIX,
        activity=[(date(2026, 3, 1), Decimal("-639.81"))],
    ) == Decimal("371.95")


def test_unposted_interest_includes_charges_due_but_not_posted_compounding_into_the_rest() -> None:
    # March 15th's charge was never posted (no payment arrived): 493.86 for the whole quiet
    # period, then 10 days on 100493.86.
    assert unposted_interest(
        _elm_terms(), since=date(2026, 2, 15), balance=Decimal("100000.00"), on=date(2026, 3, 25), rates=SIX,
    ) == Decimal("493.86") + Decimal("162.90")


def test_no_interest_is_unposted_on_the_day_of_the_last_charge() -> None:
    assert unposted_interest(
        _elm_terms(), since=date(2026, 2, 15), balance=Decimal("100000.00"), on=date(2026, 2, 15), rates=SIX,
    ) == Decimal("0.00")


# --- period_start ---------------------------------------------------------------------------


@pytest.mark.parametrize("frequency, first, second_day, scheduled, expected", [
    ("monthly", date(2026, 1, 31), None, date(2026, 3, 31), date(2026, 2, 28)),
    ("monthly", date(2026, 1, 31), None, date(2026, 1, 31), date(2025, 12, 31)),
    ("semi_monthly", date(2026, 2, 1), 15, date(2026, 3, 1), date(2026, 2, 15)),
    ("semi_monthly", date(2026, 2, 1), 15, date(2026, 3, 15), date(2026, 3, 1)),
    ("fortnightly", date(2026, 2, 6), None, date(2026, 3, 6), date(2026, 2, 20)),
    ("weekly", date(2026, 2, 6), None, date(2026, 2, 6), date(2026, 1, 30)),
])
def test_period_start_is_the_scheduled_date_one_period_before(frequency, first, second_day, scheduled, expected) -> None:
    terms = LoanTerms(
        start_date=date(2025, 12, 1), maturity_date=date(2030, 12, 1), amortization_months=300,
        compounding="semi_annual", payment_frequency=frequency, first_payment_date=first,
        second_payment_day=second_day,
    )
    assert period_start(terms, scheduled) == expected


# --- renewal defaults (#387) ------------------------------------------------------------------


@pytest.mark.parametrize("frequency, first_payment", [
    ("monthly", date(2031, 2, 15)),
    ("semi_monthly", date(2031, 2, 15)),
    ("weekly", date(2031, 1, 22)),
    ("accelerated_fortnightly", date(2031, 1, 29)),
])
def test_a_renewal_defaults_to_the_same_term_one_period_on_over_the_amortization_left(frequency, first_payment) -> None:
    terms = LoanTerms(
        start_date=date(2026, 1, 15), maturity_date=date(2031, 1, 15), amortization_months=300,
        compounding="semi_annual", payment_frequency=frequency, first_payment_date=date(2026, 2, 15),
        second_payment_day=1 if frequency == "semi_monthly" else None,
    )

    defaults = renewal_defaults(terms)

    assert (defaults.maturity_date, defaults.first_payment_date, defaults.amortization_months) == (
        date(2036, 1, 15), first_payment, 240,
    )


def test_a_renewal_of_a_loan_shorter_than_a_month_defaults_to_a_one_month_term() -> None:
    terms = LoanTerms(
        start_date=date(2026, 1, 15), maturity_date=date(2026, 2, 1), amortization_months=1,
        compounding="monthly", payment_frequency="monthly", first_payment_date=date(2026, 2, 1),
    )

    defaults = renewal_defaults(terms)

    assert (defaults.maturity_date, defaults.amortization_months) == (date(2026, 3, 1), 1)


# --- odd-days interest: simple or compound ---------------------------------------------------
#
# 5% compounded semi-annually has an effective annual rate of 1.025^2 - 1 = 5.0625%. On
# $250,000 for 10 days the simple odd-days formula gives 250000 x 0.050625 x 10/365 = $346.7466
# and the compounding one 250000 x (1.050625^(10/365) - 1) = $338.4839.

def _odd_days_terms(**overrides) -> LoanTerms:
    # A first payment 10 days after the start date: the first charge is an odd period.
    return _terms(
        start_date=date(2026, 1, 22), first_payment_date=date(2026, 2, 1), compounding="semi_annual", **overrides,
    )


def _first_charge(terms: LoanTerms) -> Decimal:
    charges = interest_charges(
        terms, since=terms.start_date, balance=Decimal("250000"), until=terms.first_payment_date,
        rates=[(terms.start_date, Decimal("5"))],
    )
    assert [c.date for c in charges] == [terms.first_payment_date]
    return charges[0].amount


def test_the_simple_odd_days_method_charges_the_effective_annual_rate_pro_rata_over_365_days() -> None:
    assert _first_charge(_odd_days_terms(odd_days_method="simple")) == Decimal("346.75")


def test_the_compound_odd_days_method_compounds_the_effective_annual_rate_over_the_days() -> None:
    assert _first_charge(_odd_days_terms(odd_days_method="compound")) == Decimal("338.48")


def test_loan_terms_default_to_the_simple_odd_days_method() -> None:
    terms = LoanTerms(
        start_date=date(2026, 1, 22), maturity_date=date(2031, 1, 1), amortization_months=300,
        compounding="semi_annual", payment_frequency="monthly", first_payment_date=date(2026, 2, 1),
    )
    assert terms.odd_days_method == "simple"
    assert _first_charge(terms) == Decimal("346.75")


@pytest.mark.parametrize("method", ["simple", "compound"])
def test_a_regular_period_is_charged_at_the_periodic_rate_whichever_odd_days_method(method) -> None:
    # One whole month at 6% compounded semi-annually: 100000 x 0.4938622% = $493.86.
    terms = _terms(odd_days_method=method)
    charges = interest_charges(
        terms, since=date(2026, 2, 1), balance=Decimal("100000"), until=date(2026, 3, 1),
        rates=[(terms.start_date, Decimal("6"))],
    )
    assert [(c.date, c.amount) for c in charges] == [(date(2026, 3, 1), Decimal("493.86"))]


def test_the_simple_method_charges_each_run_of_days_at_its_own_balance() -> None:
    # $10,000 paid down 4 days into the 10-day odd period: 250000 x 0.050625 x 4/365
    # + 240000 x 0.050625 x 6/365 = 138.6986 + 199.7260 = $338.42.
    terms = _odd_days_terms(odd_days_method="simple")
    charges = interest_charges(
        terms, since=terms.start_date, balance=Decimal("250000"), until=terms.first_payment_date,
        rates=[(terms.start_date, Decimal("5"))], activity=[(date(2026, 1, 26), Decimal("-10000"))],
    )
    assert charges[0].amount == Decimal("338.42")
