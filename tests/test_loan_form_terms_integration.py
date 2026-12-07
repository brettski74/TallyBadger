"""The New Loan form's terms over HTTP (#378).

- The interest adjustment is one choice (none, paid separately, deducted from the advance); its
  date is worked out as one payment period before the first payment.
- The preview cross-checks the lender's balance after the first payment and suggests the start
  date or odd-days method that would match it.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from test_loans_integration import (  # noqa: F401  (fixtures)
    api,
    chart,
    clean_database,
    ledger,
    loan_body,
    migrated_database,
    post_entry,
    terms,
)

pytestmark = pytest.mark.integration

# Advanced on 2026-01-15, regular payments on the 1st from 2026-03-01: the interest adjustment
# date is 2026-02-01, one month before the first payment.
NEW_ADVANCE = {"start_date": "2026-01-15", "first_payment_date": "2026-03-01"}


def preview(api, **overrides) -> dict:
    r = api.post("/loans/preview", json=terms(**overrides))
    assert r.status_code == 200, r.text
    return r.json()


# --- interest adjustment ------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["separate", "deducted_from_advance"])
def test_the_interest_adjustment_date_is_one_period_before_the_first_payment(api, chart, ledger, mode) -> None:
    post_entry(ledger, "2026-01-15", chart["trust"], "100000.00", chart["mortgage"])
    r = api.post("/loans", json=loan_body(chart, interest_adjustment_mode=mode, **NEW_ADVANCE))
    assert r.status_code == 201, r.text
    assert (r.json()["interest_adjustment_date"], r.json()["interest_adjustment_mode"]) == ("2026-02-01", mode)

    rows = preview(api, interest_adjustment_mode=mode, **NEW_ADVANCE)["rows"]
    assert [(row["date"], row["kind"]) for row in rows[:2]] == [
        ("2026-02-01", "interest_adjustment"), ("2026-03-01", "payment"),
    ]


def test_a_fortnightly_interest_adjustment_date_is_two_weeks_before_the_first_payment(api) -> None:
    rows = preview(
        api, start_date="2026-01-15", first_payment_date="2026-02-13", payment_frequency="fortnightly",
        interest_adjustment_mode="separate",
    )["rows"]
    assert (rows[0]["date"], rows[0]["kind"]) == ("2026-01-30", "interest_adjustment")


def test_without_an_interest_adjustment_the_first_charge_covers_the_whole_first_interval(api, chart, ledger) -> None:
    post_entry(ledger, "2026-01-15", chart["trust"], "100000.00", chart["mortgage"])
    r = api.post("/loans", json=loan_body(chart, **NEW_ADVANCE))
    assert r.status_code == 201, r.text
    assert (r.json()["interest_adjustment_date"], r.json()["interest_adjustment_mode"]) == (None, None)
    assert [row["kind"] for row in preview(api, **NEW_ADVANCE)["rows"][:1]] == ["payment"]


def test_an_interest_adjustment_needs_a_first_payment_more_than_one_period_after_the_start(api) -> None:
    r = api.post("/loans/preview", json=terms(interest_adjustment_mode="separate"))  # 2026-01-15, then 2026-02-15
    assert r.status_code == 422, r.text
    detail = str(r.json()["detail"])
    assert "interest adjustment date 2026-01-15" in detail
    assert "one period before the first payment 2026-02-15" in detail
    assert "start_date 2026-01-15" in detail


# --- cross-checking the lender's balance after the first payment ------------------------------


def _balance_after_first_payment(api, **overrides) -> str:
    rows = preview(api, **overrides)["rows"]
    return next(row["balance"] for row in rows if row["kind"] == "payment")


def test_without_a_lenders_balance_there_is_no_check(api) -> None:
    assert preview(api)["first_payment_check"] is None


def test_a_matching_lenders_balance_after_the_first_payment_is_confirmed(api) -> None:
    ours = _balance_after_first_payment(api)
    check = preview(api, first_payment_balance=ours)["first_payment_check"]
    assert check == {
        "first_payment_date": "2026-02-15", "lender_balance": ours, "calculated_balance": ours,
        "difference": "0.00", "matches": True, "suggestions": [],
    }


def test_a_mismatch_suggests_the_start_date_the_day_before_when_that_matches(api) -> None:
    # An odd first period (2026-01-15 to 2026-02-01) is sensitive to the start date.
    odd = {"first_payment_date": "2026-02-01"}
    lenders = _balance_after_first_payment(api, **{**odd, "start_date": "2026-01-14"})
    ours = _balance_after_first_payment(api, **odd)
    check = preview(api, first_payment_balance=lenders, **odd)["first_payment_check"]
    assert (check["matches"], check["calculated_balance"]) == (False, ours)
    assert check["suggestions"] == [
        {"start_date": "2026-01-14", "odd_days_method": "compound", "calculated_balance": lenders},
    ]


def test_a_mismatch_suggests_the_other_odd_days_method_when_that_matches(api) -> None:
    odd = {"first_payment_date": "2026-02-01"}
    lenders = _balance_after_first_payment(api, odd_days_method="simple", **odd)
    check = preview(api, first_payment_balance=lenders, odd_days_method="compound", **odd)["first_payment_check"]
    assert check["suggestions"] == [
        {"start_date": "2026-01-15", "odd_days_method": "simple", "calculated_balance": lenders},
    ]


def test_a_mismatch_nothing_explains_has_no_suggestions(api) -> None:
    check = preview(api, first_payment_balance="12345.67")["first_payment_check"]
    assert (check["matches"], check["suggestions"]) == (False, [])
    # The difference is ours less the lender's.
    assert Decimal(check["difference"]) == Decimal(check["calculated_balance"]) - Decimal("12345.67")


def test_correcting_the_interest_adjustment_or_the_first_payment_moves_its_date(api, chart, ledger) -> None:
    post_entry(ledger, "2026-01-15", chart["trust"], "100000.00", chart["mortgage"])
    loan = api.post("/loans", json=loan_body(chart, **NEW_ADVANCE)).json()

    r = api.patch(f"/loans/{loan['id']}", json={"interest_adjustment_mode": "separate"})
    assert r.status_code == 200, r.text
    assert r.json()["interest_adjustment_date"] == "2026-02-01"

    r = api.patch(f"/loans/{loan['id']}", json={"first_payment_date": "2026-03-15"})
    assert r.status_code == 200, r.text
    assert r.json()["interest_adjustment_date"] == "2026-02-15"

    r = api.patch(f"/loans/{loan['id']}", json={"interest_adjustment_mode": None})
    assert r.status_code == 200, r.text
    assert (r.json()["interest_adjustment_date"], r.json()["interest_adjustment_mode"]) == (None, None)


def test_the_interest_adjustment_date_can_not_be_set_directly(api, chart, ledger) -> None:
    post_entry(ledger, "2026-01-15", chart["trust"], "100000.00", chart["mortgage"])
    loan = api.post("/loans", json=loan_body(chart, **NEW_ADVANCE)).json()
    r = api.patch(f"/loans/{loan['id']}", json={"interest_adjustment_date": "2026-02-01"})
    assert r.status_code == 422, r.text


# --- the standard payment on its own ----------------------------------------------------------

PAYMENT_TERMS = ("opening_balance", "annual_rate", "compounding", "payment_frequency", "amortization_months")


@pytest.mark.parametrize("frequency", ["monthly", "semi_monthly", "accelerated_fortnightly"])
def test_the_standard_payment_needs_only_the_balance_rate_compounding_frequency_and_amortization(api, frequency) -> None:
    full = terms(payment_frequency=frequency, **({"second_payment_day": 1} if frequency == "semi_monthly" else {}))
    r = api.post("/loans/standard-payment", json={key: full[key] for key in PAYMENT_TERMS})
    assert r.status_code == 200, r.text
    assert r.json() == {"standard_payment": preview(api, **full)["standard_payment"]}


def test_the_standard_payment_refuses_terms_it_can_not_work_from(api) -> None:
    body = {key: terms()[key] for key in PAYMENT_TERMS}
    assert api.post("/loans/standard-payment", json={**body, "amortization_months": 0}).status_code == 422
    assert api.post("/loans/standard-payment", json={**body, "opening_balance": "-1"}).status_code == 422
    missing = {key: value for key, value in body.items() if key != "annual_rate"}
    assert api.post("/loans/standard-payment", json=missing).status_code == 422
