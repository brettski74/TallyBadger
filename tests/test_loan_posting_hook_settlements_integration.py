"""The Loan posting hook (#381) on settlements and accrual plans, through the real API.

Any journal write that touches a Loan's liability account (ADR-0007) recomputes its Interest
charges and is refused on or before its latest Loan reconciliation: here a bill paid by drawing
on the Loan (a settlement whose cash account is the Loan's account), and accrual plan entries
whose payables bridge is the Loan's account. The Elm St mortgage: $100,000 from 2026-01-15 at
6% compounded semi-annually, $639.81 a month from 2026-02-15. After the February payment
99,854.05 is owed and March's charge is the periodic 493.14; $5,000 more owed from 2026-02-20
puts the March period on the daily basis: 99,854.05 x (1.03^(10/365) - 1) for 5 days plus
104,854.05 x (1.03^(46/365) - 1) for 23 days = 80.90 + 391.33 = 472.23 (from 2026-03-10:
23 days then 5 days = 457.62).
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from test_loan_interest_integration import charges as charge_rows
from test_loan_interest_integration import make_loan, pay
from test_loans_integration import (  # noqa: F401  (fixtures)
    api,
    chart,
    clean_database,
    ledger,
    migrated_database,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def roofer(api, chart) -> dict[str, int]:
    """A vendor, a repairs expense account and the ledger's payables account."""
    repairs = api.post("/accounts", json={"name": "Repairs", "type": "expense"}).json()["id"]
    payables = api.post("/accounts", json={"name": "Accounts payable", "type": "liability"}).json()["id"]
    party = api.post("/parties", json={"name": "Roofer", "role": "vendor"}).json()["id"]
    return {"repairs": repairs, "payables": payables, "party": party}


def bridge(api, account_id: int) -> None:
    r = api.patch("/ledger-settings", json={"accounts_payable_account_id": account_id})
    assert r.status_code == 200, r.text


def plan_body(roofer, day: str = "2026-02-20") -> dict:
    return {
        "name": "Roof repair", "direction": "expense", "party_id": roofer["party"],
        "target_account_id": roofer["repairs"], "frequency": "monthly_day",
        "start_date": day, "end_date": day, "amount": "5000.00", "summary_template": "{plan}",
        "day_of_month": int(day[-2:]),
    }


def charges(api, chart) -> dict[str, Decimal]:
    return {day: Decimal(amount) for day, amount in charge_rows(api, chart)}


def reconcile(api, loan: dict, on: str, balance: str) -> None:
    r = api.post(f"/loans/{loan['id']}/reconciliations", json={"reconciled_on": on, "lender_balance": balance})
    assert r.status_code == 201, r.text


def settle(api, roofer, cash_account_id: int, day: str = "2026-02-20"):
    obligation = api.get(f"/obligations/{roofer['party']}").json()[0]
    return api.post("/settlements", json={
        "party_id": roofer["party"], "settlement_type": "payment", "event_date": day, "amount": "5000.00",
        "cash_account_id": cash_account_id, "allocations": [{"obligation_id": obligation["id"], "amount": "5000.00"}],
    })


# --- settlements ---------------------------------------------------------------------------


def test_paying_a_bill_by_drawing_on_the_loan_recomputes_its_interest_charges(api, chart, ledger, roofer) -> None:
    make_loan(api, chart, ledger)
    bridge(api, roofer["payables"])
    assert api.post("/accrual-plans", json=plan_body(roofer)).status_code == 201
    pay(api, chart, "2026-02-15")
    pay(api, chart, "2026-03-15")
    before = charges(api, chart)

    r = settle(api, roofer, chart["mortgage"])

    assert r.status_code == 201, r.text
    after = charges(api, chart)
    assert after["2026-02-15"] == before["2026-02-15"]
    assert (before["2026-03-15"], after["2026-03-15"]) == (Decimal("493.14"), Decimal("472.23"))


def test_a_settlement_on_the_loans_account_on_or_before_its_reconciliation_is_refused(
    api, chart, ledger, roofer,
) -> None:
    loan = make_loan(api, chart, ledger)
    bridge(api, roofer["payables"])
    assert api.post("/accrual-plans", json=plan_body(roofer)).status_code == 201
    pay(api, chart, "2026-02-15")
    reconcile(api, loan, "2026-02-28", "99900.00")

    r = settle(api, roofer, chart["mortgage"])

    assert r.status_code == 422, r.text
    assert 'Loan "Elm St mortgage" is reconciled to 2026-02-28' in r.json()["detail"]
    assert api.get(f"/obligations/{roofer['party']}").json()[0]["open_amount"] == "5000.00"


# --- accrual plans -------------------------------------------------------------------------


def test_accrual_plan_entries_on_the_loans_account_recompute_its_interest_charges(api, chart, ledger, roofer) -> None:
    make_loan(api, chart, ledger)
    bridge(api, chart["mortgage"])
    pay(api, chart, "2026-02-15")
    pay(api, chart, "2026-03-15")
    before = charges(api, chart)

    r = api.post("/accrual-plans", json=plan_body(roofer))
    assert r.status_code == 201, r.text
    created = charges(api, chart)
    assert created["2026-03-15"] == Decimal("472.23")

    r = api.patch(f"/accrual-plans/{r.json()['id']}", json=plan_body(roofer, "2026-03-10"))
    assert r.status_code == 200, r.text
    moved = charges(api, chart)
    assert moved["2026-03-15"] == Decimal("457.62")

    assert api.delete(f"/accrual-plans/{r.json()['id']}").status_code == 204
    assert charges(api, chart) == before


def test_accrual_plan_writes_on_or_before_the_loans_reconciliation_are_refused(api, chart, ledger, roofer) -> None:
    loan = make_loan(api, chart, ledger)
    bridge(api, chart["mortgage"])
    plan = api.post("/accrual-plans", json=plan_body(roofer)).json()
    pay(api, chart, "2026-02-15")
    reconcile(api, loan, "2026-02-28", "104900.00")

    r = api.post("/accrual-plans", json={**plan_body(roofer, "2026-02-25"), "name": "Gutters"})
    assert r.status_code == 422, r.text
    assert 'Loan "Elm St mortgage" is reconciled to 2026-02-28' in r.json()["detail"]
    r = api.patch(f"/accrual-plans/{plan['id']}", json=plan_body(roofer, "2026-03-10"))
    assert r.status_code == 422, r.text
    r = api.delete(f"/accrual-plans/{plan['id']}")
    assert r.status_code == 422, r.text
    assert [p["name"] for p in api.get("/accrual-plans").json()["plans"]] == ["Roof repair"]
