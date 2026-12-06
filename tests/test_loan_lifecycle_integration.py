"""How a Loan ends (#386, #387, #388 together): Renew and Pay out exclude each other, and either
settles a matured Loan's `matured_with_balance` warning, through the real routes.

The short Elm St mortgage of the Renew tests: $100,000 from 2026-01-15 at 6% compounded
semi-annually, $639.81 a month from 2026-02-15, maturing 2026-04-15.
"""

from __future__ import annotations

from datetime import date

import pytest

from test_loan_interest_integration import make_loan, pay
from test_loan_renew_integration import get, matured_elm_st, renew, today  # noqa: F401  (fixture)
from test_loans_integration import (  # noqa: F401  (fixtures)
    api,
    chart,
    clean_database,
    ledger,
    migrated_database,
)

pytestmark = pytest.mark.integration


def kinds(loan: dict) -> list[str]:
    return [w["kind"] for w in loan["warnings"]]


def test_a_renewed_loan_cant_be_paid_out(api, chart, ledger, today) -> None:
    loan = matured_elm_st(api, chart, ledger)
    today(date(2026, 5, 1))
    renewal = renew(api, loan)
    before = get(api, loan["id"])

    r = api.post(f"/loans/{loan['id']}/payout", json={
        "payout_date": "2026-04-15", "adjustment_account_id": chart["equity"],
    })

    assert r.status_code == 409, r.text
    assert "Elm St mortgage" in r.json()["detail"]
    assert "renewed" in r.json()["detail"]
    after = get(api, loan["id"])
    assert (after["payout_date"], after["reconciliations"]) == (None, before["reconciliations"])
    assert get(api, renewal["id"])["predecessor_loan_id"] == loan["id"]


def test_a_paid_out_loan_cant_be_renewed(api, chart, ledger, today) -> None:
    loan = make_loan(api, chart, ledger, maturity_date="2026-04-15")
    pay(api, chart, "2026-02-15")
    pay(api, chart, "2026-03-15")
    today(date(2026, 5, 1))
    r = api.post(f"/loans/{loan['id']}/payout", json={
        "payout_date": "2026-04-01", "adjustment_account_id": chart["equity"],
    })
    assert r.status_code == 200, r.text

    r = api.post(f"/loans/{loan['id']}/renew", json={
        "lender_balance": "1000.00", "annual_rate": "4.5", "maturity_date": "2031-04-15",
        "first_payment_date": "2026-05-15",
    })

    assert r.status_code == 409, r.text
    assert 'Loan "Elm St mortgage" was paid out' in r.json()["detail"]
    assert get(api, loan["id"])["renewal_loan_id"] is None


def test_renewing_a_matured_loan_settles_its_matured_with_balance_warning(api, chart, ledger, today) -> None:
    loan = make_loan(api, chart, ledger, maturity_date="2026-04-15")
    pay(api, chart, "2026-02-15")
    pay(api, chart, "2026-03-15")
    today(date(2026, 5, 1))
    assert "matured_with_balance" in kinds(get(api, loan["id"]))

    renew(api, loan)

    assert "matured_with_balance" not in kinds(get(api, loan["id"]))


def test_paying_out_a_loan_settles_its_matured_with_balance_warning(api, chart, ledger, today) -> None:
    loan = make_loan(api, chart, ledger, maturity_date="2026-04-15")
    pay(api, chart, "2026-02-15")
    pay(api, chart, "2026-03-15")
    today(date(2026, 5, 1))
    assert "matured_with_balance" in kinds(get(api, loan["id"]))

    r = api.post(f"/loans/{loan['id']}/payout", json={
        "payout_date": "2026-04-01", "adjustment_account_id": chart["equity"],
    })
    assert r.status_code == 200, r.text

    assert "matured_with_balance" not in kinds(r.json())
    assert "matured_with_balance" not in kinds(get(api, loan["id"]))
