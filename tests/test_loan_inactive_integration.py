"""Inactive accounts and parties on Loans (STYLE "Inactive objects"), through the real API.

Inactive blocks new associations, not existing ones: naming an inactive account or lender is
refused wherever a Loan flow introduces it (create, PATCH, reconcile, pay out, renew), while a
Loan already pointing at one that was deactivated later keeps working: unrelated edits, the
same ids sent again, and a Renewal inheriting its lender. Posting to an inactive account is
refused ledger-wide, so a Loan's Interest charges and adjustments still need active accounts.
"""

from __future__ import annotations

from datetime import date

import pytest

from test_loan_interest_integration import make_loan, pay
from test_loan_renew_integration import matured_elm_st, renew, today  # noqa: F401  (fixtures)
from test_loans_integration import (  # noqa: F401  (fixtures)
    api,
    chart,
    clean_database,
    ledger,
    loan_body,
    migrated_database,
    post_entry,
)

pytestmark = pytest.mark.integration


def deactivate_account(api, account_id: int) -> None:
    r = api.patch(f"/accounts/{account_id}", json={"is_active": False})
    assert r.status_code == 200, r.text


def deactivate_party(api, party_id: int) -> None:
    r = api.patch(f"/parties/{party_id}", json={"is_active": False})
    assert r.status_code == 200, r.text


def new_account(api, name: str, type_: str) -> int:
    r = api.post("/accounts", json={"name": name, "type": type_})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def refused(r, *words: str) -> None:
    assert r.status_code == 422, r.text
    detail = str(r.json()["detail"])
    for word in words:
        assert word in detail, detail


# --- create --------------------------------------------------------------------------------


def test_creating_a_loan_with_an_inactive_lender_or_account_is_refused(api, chart, ledger) -> None:
    post_entry(ledger, "2026-01-15", chart["trust"], "100000.00", chart["mortgage"])
    deactivate_party(api, chart["lender"])
    refused(api.post("/loans", json=loan_body(chart)), "Elm St mortgage", "First Bank", "inactive")

    api.patch(f"/parties/{chart['lender']}", json={"is_active": True})
    deactivate_account(api, chart["interest"])
    refused(api.post("/loans", json=loan_body(chart)), "Elm St mortgage", "Mortgage interest", "inactive")

    old = new_account(api, "Old equity", "equity")
    deactivate_account(api, old)
    refused(
        api.post("/loans", json=loan_body(
            chart, interest_account_id=new_account(api, "Interest 2", "expense"),
            opening_balance="99000.00", adjustment_account_id=old,
        )),
        "Old equity", "inactive",
    )


# --- PATCH ---------------------------------------------------------------------------------


def test_patching_in_an_inactive_interest_account_or_lender_is_refused(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    old_interest = new_account(api, "Old interest", "expense")
    deactivate_account(api, old_interest)
    r = api.patch(f"/loans/{loan['id']}", json={"interest_account_id": old_interest})
    refused(r, "Elm St mortgage", "Old interest", "inactive")

    other = api.post("/parties", json={"name": "Old Lender", "role": "vendor"}).json()["id"]
    deactivate_party(api, other)
    refused(api.patch(f"/loans/{loan['id']}", json={"lender_party_id": other}), "Old Lender", "inactive")


def test_a_loan_whose_lender_and_interest_account_were_deactivated_still_takes_edits(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    deactivate_party(api, chart["lender"])
    deactivate_account(api, chart["interest"])

    r = api.patch(f"/loans/{loan['id']}", json={"name": "Elm St (renamed)"})
    assert r.status_code == 200, r.text
    r = api.patch(f"/loans/{loan['id']}", json={
        "lender_party_id": chart["lender"], "interest_account_id": chart["interest"], "grace_days": 7,
    })
    assert r.status_code == 200, r.text
    assert (r.json()["lender_party_id"], r.json()["interest_account_id"], r.json()["grace_days"]) == (
        chart["lender"], chart["interest"], 7,
    )


def test_changing_only_the_interest_account_doesnt_recheck_an_inactive_lender(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    deactivate_party(api, chart["lender"])
    interest = new_account(api, "Interest 2", "expense")

    r = api.patch(f"/loans/{loan['id']}", json={"interest_account_id": interest})
    assert r.status_code == 200, r.text
    assert r.json()["interest_account_id"] == interest


# --- reconcile -----------------------------------------------------------------------------


def test_reconciling_to_an_inactive_adjustment_account_is_refused(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    old = new_account(api, "Old equity", "equity")
    deactivate_account(api, old)
    r = api.post(f"/loans/{loan['id']}/reconciliations", json={
        "reconciled_on": "2026-02-15", "lender_balance": "99000.00", "adjustment_account_id": old,
    })
    refused(r, "Elm St mortgage", "Old equity", "inactive")


def test_reconciling_to_a_deactivated_interest_account_by_default_is_refused(api, chart, ledger) -> None:
    """Posting to an inactive account is refused ledger-wide, so the default adjustment account must be active."""
    loan = make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    deactivate_account(api, chart["interest"])
    r = api.post(f"/loans/{loan['id']}/reconciliations", json={
        "reconciled_on": "2026-02-15", "lender_balance": "99000.00",
    })
    refused(r, "Elm St mortgage", "Mortgage interest", "inactive")


# --- pay out -------------------------------------------------------------------------------


def test_paying_out_to_an_inactive_penalty_or_adjustment_account_is_refused(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    penalties = new_account(api, "Old penalties", "expense")
    deactivate_account(api, penalties)
    r = api.post(f"/loans/{loan['id']}/payout", json={
        "payout_date": "2026-03-01", "penalty_amount": "100.00", "penalty_account_id": penalties,
    })
    refused(r, "Elm St mortgage", "Old penalties", "inactive")

    old = new_account(api, "Old equity", "equity")
    deactivate_account(api, old)
    r = api.post(f"/loans/{loan['id']}/payout", json={"payout_date": "2026-03-01", "adjustment_account_id": old})
    refused(r, "Elm St mortgage", "Old equity", "inactive")


# --- renew ---------------------------------------------------------------------------------


def test_renewing_onto_an_inactive_interest_account_or_lender_is_refused(api, chart, ledger, today) -> None:
    loan = matured_elm_st(api, chart, ledger)
    today(date(2026, 5, 1))
    old = new_account(api, "Old interest", "expense")
    deactivate_account(api, old)
    r = api.post(f"/loans/{loan['id']}/renew", json={
        "lender_balance": "99000.00", "annual_rate": "4.5", "maturity_date": "2031-04-15",
        "first_payment_date": "2026-05-15", "interest_account_id": old,
    })
    refused(r, "Elm St mortgage", "Old interest", "inactive")


def test_a_renewal_inherits_a_deactivated_lender(api, chart, ledger, today) -> None:
    loan = matured_elm_st(api, chart, ledger)
    today(date(2026, 5, 1))
    deactivate_party(api, chart["lender"])

    renewal = renew(api, loan, adjustment_account_id=chart["equity"])

    assert (renewal["lender_party_id"], renewal["interest_account_id"]) == (chart["lender"], chart["interest"])
