"""Rate and payment changes, and correcting a Loan's terms (#385): the books follow.

The Elm St mortgage of the payment tests: $100,000 at 6% compounded semi-annually, $639.81 a
month from 2026-02-15, paid on time through April (charges 493.86, 493.14, 492.42). At 7% the
periodic equivalent is 1.035^(1/6) - 1 = 0.5750039%, so April's charge on 99707.38 is 573.32.
"""

from __future__ import annotations

import pytest
from psycopg import connect

from test_loan_interest_integration import charges, make_loan, pay
from test_loans_integration import (  # noqa: F401  (fixtures)
    api,
    chart,
    clean_database,
    ledger,
    loan_body,
    migrated_database,
)

pytestmark = pytest.mark.integration

ON_TIME = [("2026-02-15", "493.86"), ("2026-03-15", "493.14"), ("2026-04-15", "492.42")]


def _paid_through_april(api, chart, ledger, **overrides) -> dict:
    loan = make_loan(api, chart, ledger, **overrides)
    for day in ("2026-02-15", "2026-03-15", "2026-04-15"):
        pay(api, chart, day)
    assert charges(api, chart) == ON_TIME
    return loan


def _reconciled(integration_db_url: str, loan_id: int, on: str, balance: str) -> None:
    """A later Loan reconciliation, recorded directly so that nothing is posted and the charges stay put."""
    with connect(integration_db_url) as conn:
        conn.execute(
            "INSERT INTO loan_reconciliations (loan_id, reconciled_on, lender_balance) VALUES (%s, %s, %s)",
            (loan_id, on, balance),
        )


# --- adding changes ------------------------------------------------------------------------


def test_adding_a_rate_change_recomputes_the_later_interest_charges(api, chart, ledger) -> None:
    loan = _paid_through_april(api, chart, ledger)
    r = api.post(f"/loans/{loan['id']}/changes", json={"effective_date": "2026-03-15", "annual_rate": "7"})
    assert r.status_code == 201, r.text
    added = r.json()["changes"][-1]
    # Held: the payment stays what it was.
    assert (added["effective_date"], added["annual_rate"], added["payment"]) == ("2026-03-15", "7.000000", None)
    assert (r.json()["current_rate"], r.json()["current_payment"]) == ("7.000000", "639.81")
    assert charges(api, chart) == [("2026-02-15", "493.86"), ("2026-03-15", "493.14"), ("2026-04-15", "573.32")]


def test_a_recalculated_rate_change_records_the_payment_that_keeps_the_remaining_amortization(
    api, chart, ledger,
) -> None:
    loan = _paid_through_april(api, chart, ledger, rate_change_policy="recalculated")
    r = api.post(f"/loans/{loan['id']}/changes", json={"effective_date": "2026-03-15", "annual_rate": "7"})
    assert r.status_code == 201, r.text
    # 99854.05 owed going into March 15th, 298 months left, at 0.5750039% a month.
    assert r.json()["changes"][-1]["payment"] == "701.16"
    assert r.json()["current_payment"] == "701.16"


def test_an_explicit_payment_overrides_the_policy(api, chart, ledger) -> None:
    loan = _paid_through_april(api, chart, ledger, rate_change_policy="recalculated")
    r = api.post(
        f"/loans/{loan['id']}/changes",
        json={"effective_date": "2026-03-15", "annual_rate": "7", "payment": "700.00"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["changes"][-1]["payment"] == "700.00"


def test_a_payment_only_change_leaves_the_interest_charges_alone(api, chart, ledger) -> None:
    loan = _paid_through_april(api, chart, ledger)
    r = api.post(f"/loans/{loan['id']}/changes", json={"effective_date": "2026-03-15", "payment": "650.00"})
    assert r.status_code == 201, r.text
    assert (r.json()["current_rate"], r.json()["current_payment"]) == ("6.000000", "650.00")
    assert charges(api, chart) == ON_TIME


def test_a_change_needs_a_rate_or_a_payment_a_free_date_and_a_date_within_the_loan(api, chart, ledger) -> None:
    loan = _paid_through_april(api, chart, ledger)
    url = f"/loans/{loan['id']}/changes"
    assert api.post(url, json={"effective_date": "2026-03-15"}).status_code == 422
    assert api.post(url, json={"effective_date": "2026-03-15", "annual_rate": "7"}).status_code == 201
    r = api.post(url, json={"effective_date": "2026-03-15", "payment": "700.00"})
    assert r.status_code == 409, r.text
    assert 'Loan "Elm St mortgage" already has a change dated 2026-03-15' in r.json()["detail"]
    r = api.post(url, json={"effective_date": "2031-01-16", "annual_rate": "7"})
    assert r.status_code == 422, r.text
    assert "2031-01-15" in r.json()["detail"]
    assert api.post("/loans/999/changes", json={"effective_date": "2026-03-15", "annual_rate": "7"}).status_code == 404


def test_a_change_on_or_before_the_latest_reconciliation_is_refused(
    api, chart, ledger, integration_db_url,
) -> None:
    loan = _paid_through_april(api, chart, ledger)
    _reconciled(integration_db_url, loan["id"], "2026-03-20", "99707.38")
    r = api.post(f"/loans/{loan['id']}/changes", json={"effective_date": "2026-03-20", "annual_rate": "7"})
    assert r.status_code == 422, r.text
    assert 'Loan "Elm St mortgage" is reconciled to 2026-03-20' in r.json()["detail"]
    r = api.post(f"/loans/{loan['id']}/changes", json={"effective_date": "2026-03-21", "annual_rate": "7"})
    assert r.status_code == 201, r.text
    # April's period now holds a rate change: 6% to March 21st, then 7% (daily basis).
    assert charges(api, chart)[:2] == ON_TIME[:2]
    assert charges(api, chart)[2] != ON_TIME[2]


# --- deleting changes ----------------------------------------------------------------------


def test_deleting_a_change_after_the_latest_reconciliation_recomputes(api, chart, ledger) -> None:
    loan = _paid_through_april(api, chart, ledger)
    r = api.post(f"/loans/{loan['id']}/changes", json={"effective_date": "2026-03-15", "annual_rate": "7"})
    change_id = r.json()["changes"][-1]["id"]
    assert charges(api, chart)[-1] == ("2026-04-15", "573.32")
    r = api.delete(f"/loans/{loan['id']}/changes/{change_id}")
    assert r.status_code == 204, r.text
    assert charges(api, chart) == ON_TIME
    assert [c["effective_date"] for c in api.get(f"/loans/{loan['id']}").json()["changes"]] == ["2026-01-15"]
    assert api.delete(f"/loans/{loan['id']}/changes/{change_id}").status_code == 404


def test_deleting_a_change_on_or_before_the_latest_reconciliation_is_refused(
    api, chart, ledger, integration_db_url,
) -> None:
    loan = _paid_through_april(api, chart, ledger)
    r = api.post(f"/loans/{loan['id']}/changes", json={"effective_date": "2026-03-15", "annual_rate": "7"})
    change_id = r.json()["changes"][-1]["id"]
    _reconciled(integration_db_url, loan["id"], "2026-03-20", "99707.38")
    r = api.delete(f"/loans/{loan['id']}/changes/{change_id}")
    assert r.status_code == 422, r.text
    assert 'Loan "Elm St mortgage" is reconciled to 2026-03-20' in r.json()["detail"]
    assert "2026-03-15" in r.json()["detail"]
    opening = api.get(f"/loans/{loan['id']}").json()["changes"][0]
    assert api.delete(f"/loans/{loan['id']}/changes/{opening['id']}").status_code == 422
    assert charges(api, chart)[-1] == ("2026-04-15", "573.32")


# --- correcting terms ----------------------------------------------------------------------


def test_patching_terms_recomputes_the_interest_charges(api, chart, ledger) -> None:
    loan = _paid_through_april(api, chart, ledger)
    r = api.patch(f"/loans/{loan['id']}", json={"compounding": "monthly", "name": "Elm St first mortgage"})
    assert r.status_code == 200, r.text
    assert (r.json()["compounding"], r.json()["name"]) == ("monthly", "Elm St first mortgage")
    # 6% compounded monthly is 0.5% a month: 500.00 on 100000, then 499.30 on 99860.19, 498.60 on 99719.68.
    assert charges(api, chart) == [("2026-02-15", "500.00"), ("2026-03-15", "499.30"), ("2026-04-15", "498.60")]


def test_patching_the_opening_rate_recomputes_the_interest_charges(api, chart, ledger) -> None:
    loan = _paid_through_april(api, chart, ledger)
    r = api.patch(f"/loans/{loan['id']}", json={"annual_rate": "7", "payment": "700.00"})
    assert r.status_code == 200, r.text
    opening = r.json()["changes"][0]
    assert (opening["annual_rate"], opening["payment"]) == ("7.000000", "700.00")
    # 100000 x 0.5750039% = 575.00
    assert charges(api, chart)[0] == ("2026-02-15", "575.00")


def test_patching_terms_that_do_not_change_interest_leaves_the_charges_alone(
    api, chart, ledger, integration_db_url,
) -> None:
    loan = _paid_through_april(api, chart, ledger)
    _reconciled(integration_db_url, loan["id"], "2026-03-20", "99707.38")
    r = api.patch(f"/loans/{loan['id']}", json={
        "name": "Renamed", "grace_days": 7, "rate_change_policy": "recalculated", "amortization_months": 240,
        "maturity_date": "2031-02-15",
    })
    assert r.status_code == 200, r.text
    assert (r.json()["grace_days"], r.json()["maturity_date"]) == (7, "2031-02-15")
    assert charges(api, chart) == ON_TIME


@pytest.mark.parametrize("patch", [
    {"compounding": "monthly"},
    {"annual_rate": "7"},
    {"first_payment_date": "2026-02-01"},
    {"payment_frequency": "fortnightly"},
    {"maturity_date": "2026-03-01"},
])
def test_a_term_change_affecting_dates_on_or_before_the_latest_reconciliation_is_refused(
    api, chart, ledger, integration_db_url, patch,
) -> None:
    loan = _paid_through_april(api, chart, ledger)
    _reconciled(integration_db_url, loan["id"], "2026-03-20", "99707.38")
    r = api.patch(f"/loans/{loan['id']}", json=patch)
    assert r.status_code == 422, r.text
    assert 'Loan "Elm St mortgage" is reconciled to 2026-03-20' in r.json()["detail"]
    assert charges(api, chart) == ON_TIME


def test_inconsistent_or_unknown_terms_are_refused(api, chart, ledger) -> None:
    loan = _paid_through_april(api, chart, ledger)
    r = api.patch(f"/loans/{loan['id']}", json={"payment_frequency": "semi_monthly"})
    assert r.status_code == 422, r.text
    assert "second_payment_day" in str(r.json()["detail"])
    r = api.patch(f"/loans/{loan['id']}", json={"interest_account_id": chart["bank"]})
    assert r.status_code == 422, r.text
    assert "Chequing" in r.json()["detail"]
    assert api.patch("/loans/999", json={"name": "x"}).status_code == 404


# --- permissions ---------------------------------------------------------------------------


def test_changes_and_term_corrections_need_loans_manage(client_with_permissions, api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    c = client_with_permissions("loans:read")
    missing = (403, {"detail": "Missing permission loans:manage."})
    r = c.post(f"/loans/{loan['id']}/changes", json={"effective_date": "2026-03-15", "annual_rate": "7"})
    assert (r.status_code, r.json()) == missing
    r = c.delete(f"/loans/{loan['id']}/changes/{loan['changes'][0]['id']}")
    assert (r.status_code, r.json()) == missing
    r = c.patch(f"/loans/{loan['id']}", json={"name": "x"})
    assert (r.status_code, r.json()) == missing
