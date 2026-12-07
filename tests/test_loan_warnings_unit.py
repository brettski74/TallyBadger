"""Loan warnings (#386): worked out live from the schedule and the account, never stored.

The Loan is Elm St: $100,000 at 6% compounded semi-annually over 25 years, monthly on the 15th
from 2026-02-15, $639.81 a payment (the published figure). Grace is 5 days unless a test says
otherwise. Payments are (date, amount paid).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from tallybadger.loans.calc import LoanChange, LoanTerms, project_schedule
from tallybadger.loans.warnings import LoanWarning, loan_warnings

TERMS = LoanTerms(
    start_date=date(2026, 1, 15),
    maturity_date=date(2031, 1, 15),
    amortization_months=300,
    compounding="semi_annual",
    payment_frequency="monthly",
    first_payment_date=date(2026, 2, 15),
)
PAYMENT = Decimal("639.81")
OPENING = [LoanChange(date(2026, 1, 15), Decimal("6"), PAYMENT)]


def warnings(*, today: date, payments=(), terms=TERMS, changes=OPENING, **kwargs) -> list[LoanWarning]:
    return loan_warnings(
        terms, today=today, grace_days=kwargs.pop("grace_days", 5), changes=changes,
        payments=[(date.fromisoformat(d), Decimal(a)) for d, a in payments], **kwargs,
    )


def keys(found: list[LoanWarning]) -> list[str]:
    return [w.key for w in found]


# --- grace-period matching ---------------------------------------------------------------


def test_a_payment_up_to_the_grace_period_before_the_scheduled_date_matches_it() -> None:
    assert warnings(today=date(2026, 3, 1), payments=[("2026-02-10", "639.81")]) == []


def test_a_payment_up_to_the_grace_period_after_the_scheduled_date_matches_it() -> None:
    assert warnings(today=date(2026, 3, 1), payments=[("2026-02-20", "639.81")]) == []


def test_a_payment_a_day_outside_the_grace_period_matches_nothing() -> None:
    early = warnings(today=date(2026, 3, 1), payments=[("2026-02-09", "639.81")])
    late = warnings(today=date(2026, 3, 1), payments=[("2026-02-21", "639.81")])

    assert keys(early) == ["prepayment:2026-02-09", "missed_payment:2026-02-15"]
    assert keys(late) == ["missed_payment:2026-02-15", "prepayment:2026-02-21"]


def test_the_loans_own_grace_period_sets_the_window() -> None:
    found = warnings(today=date(2026, 3, 1), payments=[("2026-02-18", "639.81")], grace_days=2)

    assert keys(found) == ["missed_payment:2026-02-15", "prepayment:2026-02-18"]


# --- missed_payment ------------------------------------------------------------------------


def test_a_payment_is_missed_only_once_the_grace_period_has_passed() -> None:
    assert warnings(today=date(2026, 2, 20)) == []
    missed = warnings(today=date(2026, 2, 21))

    assert keys(missed) == ["missed_payment:2026-02-15"]
    assert missed[0].kind == "missed_payment" and missed[0].date == date(2026, 2, 15)
    assert "639.81" in missed[0].message and "2026-02-15" in missed[0].message


def test_a_missed_payment_warning_clears_when_the_late_payment_arrives() -> None:
    before = warnings(today=date(2026, 2, 25))
    after = warnings(today=date(2026, 2, 25), payments=[("2026-02-19", "639.81")])

    assert keys(before) == ["missed_payment:2026-02-15"]
    assert after == []


def test_no_payment_is_expected_after_the_loan_ends() -> None:
    paid_out = warnings(today=date(2026, 6, 1), payout_date=date(2026, 3, 1), payments=[("2026-02-15", "639.81")])

    assert paid_out == []


# --- short_payment and prepayment ---------------------------------------------------------


def test_a_smaller_matching_payment_is_short() -> None:
    found = warnings(today=date(2026, 3, 1), payments=[("2026-02-15", "500.00")])

    assert keys(found) == ["short_payment:2026-02-15"]
    assert "500.00" in found[0].message and "139.81" in found[0].message


def test_a_larger_matching_payment_is_a_prepayment_on_its_own_date() -> None:
    found = warnings(today=date(2026, 3, 1), payments=[("2026-02-14", "1000.00")])

    assert keys(found) == ["prepayment:2026-02-14"]
    assert found[0].information


def test_a_lump_sum_beside_the_regular_payment_is_the_prepayment() -> None:
    found = warnings(
        today=date(2026, 3, 1), payments=[("2026-02-13", "10000.00"), ("2026-02-15", "639.81")],
    )

    assert keys(found) == ["prepayment:2026-02-13"]
    assert "10000.00" in found[0].message


def test_a_double_up_on_the_scheduled_date_is_one_payment_and_one_prepayment() -> None:
    found = warnings(today=date(2026, 3, 1), payments=[("2026-02-15", "639.81"), ("2026-02-15", "639.81")])

    assert keys(found) == ["prepayment:2026-02-15"]


def test_the_expected_payment_follows_payment_changes() -> None:
    changes = [*OPENING, LoanChange(date(2026, 3, 1), payment=Decimal("700.00"))]

    found = warnings(
        today=date(2026, 4, 1), changes=changes,
        payments=[("2026-02-15", "639.81"), ("2026-03-15", "639.81")],
    )

    assert keys(found) == ["short_payment:2026-03-15"]
    assert "60.19" in found[0].message


def test_a_payment_near_a_separate_interest_adjustment_is_not_a_prepayment() -> None:
    terms = LoanTerms(**{**TERMS.__dict__, "interest_adjustment_date": date(2026, 2, 1),
                         "interest_adjustment_mode": "separate", "first_payment_date": date(2026, 3, 1)})

    found = warnings(terms=terms, today=date(2026, 3, 2), payments=[("2026-02-01", "280.00"), ("2026-03-01", "639.81")])

    assert found == []


# --- payment_below_interest ---------------------------------------------------------------


def projection(*, from_date: date, balance: str, changes) -> list:
    return project_schedule(
        TERMS, from_date=from_date, balance=Decimal(balance), annual_rate=Decimal("6"), payment=PAYMENT,
        changes=changes, policy="held",
    ).rows


def test_a_held_payment_that_no_longer_covers_the_interest_after_a_rate_change_is_flagged() -> None:
    # At 9% on ~$100,000 a month's interest is about $735: the held $639.81 doesn't cover it.
    changes = [*OPENING, LoanChange(date(2026, 5, 1), annual_rate=Decimal("9"))]
    payments = [("2026-02-15", "639.81"), ("2026-03-15", "639.81")]

    found = warnings(
        today=date(2026, 3, 20), changes=changes, payments=payments,
        projected=projection(from_date=date(2026, 3, 20), balance="99800.00", changes=changes),
    )

    assert keys(found) == ["payment_below_interest:2026-05-01"]
    assert "639.81" in found[0].message


def test_a_payment_that_covers_the_interest_raises_nothing() -> None:
    changes = [*OPENING, LoanChange(date(2026, 5, 1), annual_rate=Decimal("7"))]

    found = warnings(
        today=date(2026, 1, 20), changes=changes,
        projected=projection(from_date=date(2026, 1, 20), balance="100000.00", changes=changes),
    )

    assert found == []


def test_a_payment_change_that_restores_cover_ends_the_warning_period() -> None:
    changes = [
        *OPENING, LoanChange(date(2026, 5, 1), annual_rate=Decimal("9")),
        LoanChange(date(2026, 8, 1), payment=Decimal("850.00")),
    ]

    found = warnings(
        today=date(2026, 1, 20), changes=changes,
        projected=projection(from_date=date(2026, 1, 20), balance="100000.00", changes=changes),
    )

    assert keys(found) == ["payment_below_interest:2026-05-01"]


def charged(*rows: tuple[str, str]) -> list[tuple[date, Decimal]]:
    return [(date.fromisoformat(d), Decimal(a)) for d, a in rows]


def test_a_past_payment_below_its_periods_posted_interest_charge_is_flagged_by_its_scheduled_date() -> None:
    low = [LoanChange(date(2026, 1, 15), Decimal("6"), Decimal("400.00"))]

    found = warnings(
        today=date(2026, 3, 20), changes=low,
        payments=[("2026-02-16", "400.00"), ("2026-03-15", "400.00")],
        charges=charged(("2026-02-15", "493.86"), ("2026-03-15", "494.60")),
    )

    assert keys(found) == ["payment_below_interest:2026-02-15", "payment_below_interest:2026-03-15"]
    assert "400.00" in found[0].message and "493.86" in found[0].message


def test_a_past_payment_covering_its_periods_interest_raises_nothing_even_split_by_an_on_demand_charge() -> None:
    found = warnings(
        today=date(2026, 3, 20),
        payments=[("2026-02-15", "639.81"), ("2026-03-15", "639.81")],
        charges=charged(("2026-02-15", "493.86"), ("2026-02-28", "250.00"), ("2026-03-15", "243.14")),
    )

    assert found == []


def test_a_period_with_its_payment_missed_is_a_missed_payment_not_a_payment_below_interest() -> None:
    found = warnings(today=date(2026, 3, 1), charges=charged(("2026-02-15", "493.86")))

    assert keys(found) == ["missed_payment:2026-02-15"]


def test_the_interest_adjustment_paid_separately_isnt_counted_in_the_first_periods_interest() -> None:
    terms = LoanTerms(**{
        **TERMS.__dict__, "start_date": date(2026, 1, 5), "interest_adjustment_date": date(2026, 1, 15),
        "interest_adjustment_mode": "separate",
    })
    changes = [LoanChange(date(2026, 1, 5), Decimal("6"), PAYMENT)]

    found = warnings(
        terms=terms, today=date(2026, 2, 20), changes=changes,
        payments=[("2026-01-15", "162.00"), ("2026-02-15", "639.81")],
        charges=charged(("2026-01-15", "162.00"), ("2026-02-15", "493.86")),
    )

    assert found == []


# --- matured_with_balance -----------------------------------------------------------------


SHORT = LoanTerms(**{**TERMS.__dict__, "maturity_date": date(2026, 3, 15)})
PAID = [("2026-02-15", "639.81"), ("2026-03-15", "639.81")]


def test_a_loan_past_maturity_with_a_balance_and_no_renewal_or_payout_is_flagged() -> None:
    found = warnings(terms=SHORT, today=date(2026, 3, 21), payments=PAID, balance_at_maturity=Decimal("99500.00"))

    assert keys(found) == ["matured_with_balance:2026-03-15"]
    assert "99,500.00" in found[0].message or "99500.00" in found[0].message


def test_maturity_day_itself_is_not_past_maturity() -> None:
    assert warnings(terms=SHORT, today=date(2026, 3, 15), payments=PAID, balance_at_maturity=Decimal("99500")) == []


def test_a_renewal_payout_or_zero_balance_clears_the_maturity_warning() -> None:
    common = {"terms": SHORT, "today": date(2026, 4, 1), "payments": PAID}

    assert warnings(**common, balance_at_maturity=Decimal("99500"), renewed=True) == []
    assert warnings(**common, balance_at_maturity=Decimal("0.00")) == []
    assert warnings(**{**common, "payments": PAID[:1]}, balance_at_maturity=Decimal("0"),
                    payout_date=date(2026, 3, 1)) == []
