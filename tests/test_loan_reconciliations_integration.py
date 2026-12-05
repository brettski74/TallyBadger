"""Loan reconciliations and the freeze (#383, ADR-0007), through the real API.

The Elm St mortgage: $100,000 advanced 2026-01-15 at 6% compounded semi-annually, $639.81 a
month from 2026-02-15. On-time charges are the lender's figures (493.86, 493.14, ...).
"""

from __future__ import annotations

import pytest

from test_loan_interest_integration import charges, importer, make_loan, pay  # noqa: F401  (fixtures)
from test_loans_integration import (  # noqa: F401  (fixtures)
    api,
    chart,
    clean_database,
    ledger,
    migrated_database,
)

pytestmark = pytest.mark.integration


def reconcile(api, loan: dict, reconciled_on: str, lender_balance: str, expect: int = 201, **extra) -> dict:
    r = api.post(f"/loans/{loan['id']}/reconciliations", json={
        "reconciled_on": reconciled_on, "lender_balance": lender_balance, **extra,
    })
    assert r.status_code == expect, r.text
    return r.json()


def test_a_reconciliation_posts_the_charges_due_then_adjusts_the_difference_to_interest_expense(
    api, chart, ledger,
) -> None:
    loan = make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    # March's charge is due on 2026-03-15: 99,854.05 owed + 493.14. The lender adds a $25 fee.
    out = reconcile(api, loan, "2026-03-15", "100372.19")
    latest = out["reconciliations"][-1]
    assert (latest["reconciled_on"], latest["lender_balance"], latest["adjustment_amount"]) == (
        "2026-03-15", "100372.19", "25.00",
    )
    assert latest["adjustment_account_id"] == chart["interest"]
    assert charges(api, chart) == [("2026-02-15", "493.86"), ("2026-03-15", "25.00"), ("2026-03-15", "493.14")]
    entry = api.get(f"/journal-entries/{latest['adjustment_entry_id']}").json()
    assert (entry["loan_entry_kind"], entry["entry_date"]) == ("reconciliation_adjustment", "2026-03-15")
    assert out["current_balance"] == "100372.19"


def test_a_reconciliation_between_payment_dates_charges_to_its_date_and_adjusts_to_a_chosen_account(
    api, chart, ledger,
) -> None:
    fees = api.post("/accounts", json={"name": "Bank fees", "type": "expense"}).json()["id"]
    loan = make_loan(api, chart, ledger)
    # February's period is quiet (493.86), then 13 days on 100,493.86 at the daily rate: 211.82.
    out = reconcile(api, loan, "2026-02-28", "100715.68", adjustment_account_id=fees)
    latest = out["reconciliations"][-1]
    assert (latest["adjustment_amount"], latest["adjustment_account_id"]) == ("10.00", fees)
    assert charges(api, chart) == [("2026-02-15", "493.86"), ("2026-02-28", "211.82")]
    r = api.get("/journal-entries", params={"account_ids": fees})
    assert [(e["entry_date"], e["amount"]) for e in r.json()] == [("2026-02-28", "10.00")]


def test_a_reconciliation_matching_the_books_posts_no_adjustment(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    latest = reconcile(api, loan, "2026-03-15", "100347.19")["reconciliations"][-1]
    assert (latest["adjustment_amount"], latest["adjustment_entry_id"], latest["adjustment_account_id"]) == (
        "0.00", None, None,
    )


def test_a_reconciliation_dated_on_or_before_the_latest_one_is_refused(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    r = reconcile(api, loan, "2026-01-15", "100000.00", expect=422)
    assert 'Loan "Elm St mortgage" is already reconciled to 2026-01-15' in r["detail"]
    reconcile(api, loan, "2026-03-15", "100987.00")
    for day in ("2026-03-15", "2026-03-01"):
        r = reconcile(api, loan, day, "100987.00", expect=422)
        assert "already reconciled to 2026-03-15" in r["detail"]
    assert len(api.get(f"/loans/{loan['id']}").json()["reconciliations"]) == 2


def test_a_reconciliation_after_today_or_the_loans_end_is_refused(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    assert "after today" in reconcile(api, loan, "2030-01-15", "1.00", expect=422)["detail"]
    assert "ends 2031-01-15" in reconcile(api, loan, "2031-02-15", "1.00", expect=422)["detail"]


def _entry_body(chart, entry_date: str, amount: str = "639.81") -> dict:
    return {
        "entry_date": entry_date, "summary": "Mortgage payment",
        "lines": [
            {"account_id": chart["mortgage"], "amount": amount},
            {"account_id": chart["bank"], "amount": f"-{amount}"},
        ],
    }


def test_after_reconciling_edits_deletes_and_unloads_on_or_before_its_date_are_refused(
    api, chart, ledger, importer,
) -> None:
    loan = make_loan(api, chart, ledger)
    february = pay(api, chart, "2026-02-15")
    batch = importer([("2026-03-15", "639.81")])
    reconcile(api, loan, "2026-03-15", "99707.38")

    edit = api.put(f"/journal-entries/{february['id']}", json=_entry_body(chart, "2026-02-15", "700.00"))
    assert edit.status_code == 422, edit.text
    assert 'Loan "Elm St mortgage" is reconciled to 2026-03-15' in edit.json()["detail"]
    # Moving it after the reconciliation still touches its old date.
    moved = api.put(f"/journal-entries/{february['id']}", json=_entry_body(chart, "2026-04-15"))
    assert moved.status_code == 422, moved.text
    assert api.delete(f"/journal-entries/{february['id']}").status_code == 422
    unload = api.delete(f"/import-batches/{batch['import_batch_id']}")
    assert unload.status_code == 422, unload.text
    assert api.post("/journal-entries", json=_entry_body(chart, "2026-03-15")).status_code == 422
    # The day after is open.
    assert api.post("/journal-entries", json=_entry_body(chart, "2026-03-16")).status_code == 201


def test_removing_the_latest_reconciliation_deletes_its_adjustment_and_lets_edits_through_again(
    api, chart, ledger, importer,
) -> None:
    loan = make_loan(api, chart, ledger)
    february = pay(api, chart, "2026-02-15")
    batch = importer([("2026-03-15", "639.81")])
    latest = reconcile(api, loan, "2026-03-15", "99732.38")["reconciliations"][-1]
    assert latest["adjustment_amount"] == "25.00"
    pay(api, chart, "2026-04-15")
    # April's charge is worked on the reconciled balance: 99,732.38 x the periodic rate.
    assert charges(api, chart)[-1] == ("2026-04-15", "492.54")

    r = api.delete(f"/loans/{loan['id']}/reconciliations/{latest['id']}")
    assert r.status_code == 204, r.text
    assert api.get(f"/journal-entries/{latest['adjustment_entry_id']}").status_code == 404
    assert [x["reconciled_on"] for x in api.get(f"/loans/{loan['id']}").json()["reconciliations"]] == ["2026-01-15"]
    # Without the $25, April's charge goes back to the lender's figure.
    assert charges(api, chart) == [("2026-02-15", "493.86"), ("2026-03-15", "493.14"), ("2026-04-15", "492.42")]

    edit = api.put(f"/journal-entries/{february['id']}", json=_entry_body(chart, "2026-02-15"))
    assert edit.status_code == 200, edit.text
    assert api.delete(f"/import-batches/{batch['import_batch_id']}").status_code == 204
    assert api.delete(f"/journal-entries/{february['id']}").status_code == 204


def test_only_the_latest_reconciliation_can_be_removed_and_never_the_opening_one(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    opening = loan["reconciliations"][0]
    r = api.delete(f"/loans/{loan['id']}/reconciliations/{opening['id']}")
    assert r.status_code == 409, r.text
    assert "opening Loan reconciliation" in r.json()["detail"]
    reconcile(api, loan, "2026-02-15", "100493.86")
    latest = reconcile(api, loan, "2026-03-15", "100987.00")["reconciliations"][-1]
    r = api.delete(f"/loans/{loan['id']}/reconciliations/{opening['id']}")
    assert r.status_code == 409, r.text
    assert "opening Loan reconciliation" in r.json()["detail"]
    middle = api.get(f"/loans/{loan['id']}").json()["reconciliations"][1]
    r = api.delete(f"/loans/{loan['id']}/reconciliations/{middle['id']}")
    assert r.status_code == 409, r.text
    assert "only the latest Loan reconciliation" in r.json()["detail"]
    assert api.delete(f"/loans/{loan['id']}/reconciliations/{latest['id']}").status_code == 204
    assert api.delete(f"/loans/{loan['id']}/reconciliations/{latest['id']}").status_code == 404


def test_a_viewer_cannot_reconcile_or_remove_a_reconciliation(client_with_permissions, api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    c = client_with_permissions("loans:read")
    r = c.post(f"/loans/{loan['id']}/reconciliations", json={"reconciled_on": "2026-02-15", "lender_balance": "1.00"})
    assert (r.status_code, r.json()) == (403, {"detail": "Missing permission loans:manage."})
    r = c.delete(f"/loans/{loan['id']}/reconciliations/{loan['reconciliations'][0]['id']}")
    assert (r.status_code, r.json()) == (403, {"detail": "Missing permission loans:manage."})
