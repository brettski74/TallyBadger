"""The Loan's odd-days interest method over HTTP (#378): simple by default, or compound.

The Elm St Loan starts on 2026-01-15 with its first payment on 2026-02-01: the first Interest
charge covers an odd 17 days. 6% compounded semi-annually is an effective annual rate of
1.03^2 - 1 = 6.09%, so on $100,000:

- simple: 100000 x 0.0609 x 17/365 = $283.64
- compound: 100000 x (1.0609^(17/365) - 1) = $275.72

A whole regular period is charged at the periodic rate either way (6% semi-annual is 0.4938622%
a month).
"""

from __future__ import annotations

import pytest

from test_loan_interest_integration import charges, make_loan, pay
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

ODD_FIRST_PERIOD = {"first_payment_date": "2026-02-01"}


def test_a_loan_uses_the_simple_odd_days_method_unless_told_otherwise(api, chart, ledger) -> None:
    post_entry(ledger, "2026-01-15", chart["trust"], "100000.00", chart["mortgage"])
    body = loan_body(chart, **ODD_FIRST_PERIOD)
    del body["odd_days_method"]
    r = api.post("/loans", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["odd_days_method"] == "simple"
    assert api.get(f"/loans/{r.json()['id']}").json()["odd_days_method"] == "simple"


@pytest.mark.parametrize("method, first_charge", [("simple", "283.64"), ("compound", "275.72")])
def test_the_odd_first_period_is_charged_by_the_loans_method(api, chart, ledger, method, first_charge) -> None:
    loan = make_loan(api, chart, ledger, odd_days_method=method, **ODD_FIRST_PERIOD)
    assert loan["odd_days_method"] == method
    pay(api, chart, "2026-02-01")
    assert charges(api, chart) == [("2026-02-01", first_charge)]


def test_a_regular_period_after_the_odd_one_is_charged_at_the_periodic_rate(api, chart, ledger) -> None:
    make_loan(api, chart, ledger, odd_days_method="simple", **ODD_FIRST_PERIOD)
    pay(api, chart, "2026-02-01")
    pay(api, chart, "2026-03-01")
    # 100000 + 283.64 - 639.81 = 99643.83 owed; x 0.4938622% = 492.10.
    assert charges(api, chart) == [("2026-02-01", "283.64"), ("2026-03-01", "492.10")]


def test_changing_the_odd_days_method_recomputes_the_interest_charges(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger, odd_days_method="simple", **ODD_FIRST_PERIOD)
    pay(api, chart, "2026-02-01")
    r = api.patch(f"/loans/{loan['id']}", json={"odd_days_method": "compound"})
    assert r.status_code == 200, r.text
    assert r.json()["odd_days_method"] == "compound"
    assert charges(api, chart) == [("2026-02-01", "275.72")]


def test_the_odd_days_method_can_not_be_cleared(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger, **ODD_FIRST_PERIOD)
    r = api.patch(f"/loans/{loan['id']}", json={"odd_days_method": None})
    assert r.status_code == 422, r.text
    assert api.post("/loans/preview", json=terms(odd_days_method="daily")).status_code == 422


def test_the_preview_charges_the_odd_first_period_by_the_method_given(api, chart, ledger) -> None:
    def first_row(method: str) -> dict:
        r = api.post("/loans/preview", json=terms(odd_days_method=method, **ODD_FIRST_PERIOD))
        assert r.status_code == 200, r.text
        return r.json()["rows"][0]

    assert (first_row("simple")["date"], first_row("simple")["interest"]) == ("2026-02-01", "283.64")
    assert first_row("compound")["interest"] == "275.72"
