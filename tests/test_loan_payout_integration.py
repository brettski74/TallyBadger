"""Pay out (#388, ADR-0007): end a Loan before maturity, through the real API.

The Elm St mortgage: $100,000 advanced 2026-01-15 at 6% compounded semi-annually, $639.81 a
month from 2026-02-15. After the March payment 99,707.38 is owed; 17 days to 2026-04-01 at the
daily rate add 99,707.38 x (1.03^(34/365) - 1) = 274.91 of interest.
"""

from __future__ import annotations

import pytest

from test_loan_interest_integration import charges, make_loan, pay  # noqa: F401  (fixtures)
from test_loans_integration import (  # noqa: F401  (fixtures)
    api,
    chart,
    clean_database,
    ledger,
    migrated_database,
)

pytestmark = pytest.mark.integration

PAYOUT = "2026-04-01"
OWED_AT_PAYOUT = "99982.29"  # 99,707.38 + 274.91
PENALTY = "1500.00"


@pytest.fixture
def penalties(api) -> int:
    r = api.post("/accounts", json={"name": "Prepayment penalties", "type": "expense"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def payout(api, loan: dict, expect: int = 200, **body) -> dict:
    r = api.post(f"/loans/{loan['id']}/payout", json={"payout_date": PAYOUT, **body})
    assert r.status_code == expect, r.text
    return r.json()


def loan_entries(api, chart) -> list[tuple[int, str, str | None, str]]:
    """(id, date, Loan entry kind, amount) of every entry on the mortgage account, in posting order."""
    r = api.get("/journal-entries", params={"account_ids": chart["mortgage"], "limit": 200})
    assert r.status_code == 200, r.text
    kinds = {e["id"]: api.get(f"/journal-entries/{e['id']}").json()["loan_entry_kind"] for e in r.json()}
    return sorted((e["id"], e["entry_date"], kinds[e["id"]], e["amount"]) for e in r.json())


def test_a_payout_after_the_payout_payment_charges_to_the_date_posts_the_penalty_and_closes_at_zero(
    api, chart, ledger, penalties,
) -> None:
    loan = make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    pay(api, chart, "2026-03-15")
    pay(api, chart, PAYOUT, "101482.29")  # what is owed plus the penalty

    out = payout(api, loan, penalty_amount=PENALTY, penalty_account_id=penalties)

    assert (out["status"], out["payout_date"], out["current_balance"]) == ("paid_out", PAYOUT, "0.00")
    assert charges(api, chart)[-1] == (PAYOUT, "274.91")
    on_payout_day = [(kind, amount) for _, day, kind, amount in loan_entries(api, chart) if day == PAYOUT]
    assert [kind for kind, _ in on_payout_day] == [None, "interest_charge", "prepayment_penalty"]
    r = api.get("/journal-entries", params={"account_ids": penalties})
    assert [(e["entry_date"], e["amount"]) for e in r.json()] == [(PAYOUT, PENALTY)]
    penalty = api.get(f"/journal-entries/{r.json()[0]['id']}").json()
    assert (penalty["loan_entry_kind"], penalty["loan_id"]) == ("prepayment_penalty", loan["id"])
    closing = out["reconciliations"][-1]
    assert (closing["reconciled_on"], closing["lender_balance"], closing["adjustment_amount"]) == (
        PAYOUT, "0.00", "0.00",
    )
    assert closing["adjustment_entry_id"] is None


def test_a_payout_before_the_payout_payment_without_an_adjustment_account_is_refused_with_the_remaining_balance(
    api, chart, ledger, penalties,
) -> None:
    loan = make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    pay(api, chart, "2026-03-15")
    before = loan_entries(api, chart)

    detail = payout(api, loan, expect=422, penalty_amount=PENALTY, penalty_account_id=penalties)["detail"]

    assert detail["code"] == "payout_remaining_balance"
    assert detail["remaining_balance"] == "101482.29"  # owed plus the penalty
    assert 'Loan "Elm St mortgage"' in detail["message"]
    # Nothing was written: no charge to the payout date, no penalty, still active.
    assert loan_entries(api, chart) == before
    after = api.get(f"/loans/{loan['id']}").json()
    assert (after["status"], after["payout_date"], len(after["reconciliations"])) == ("active", None, 1)


def test_naming_an_adjustment_account_closes_the_remaining_balance_to_it(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    pay(api, chart, "2026-03-15")
    pay(api, chart, PAYOUT, "99980.00")  # $2.29 short

    out = payout(api, loan, adjustment_account_id=chart["equity"])

    closing = out["reconciliations"][-1]
    assert (closing["adjustment_amount"], closing["adjustment_account_id"]) == ("-2.29", chart["equity"])
    assert (out["status"], out["current_balance"]) == ("paid_out", "0.00")


def test_a_payout_date_after_maturity_is_refused(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger, maturity_date="2026-03-15")
    r = api.post(f"/loans/{loan['id']}/payout", json={"payout_date": "2026-03-16"})
    assert r.status_code == 422, r.text
    assert "matures 2026-03-15" in r.json()["detail"]
    assert api.get(f"/loans/{loan['id']}").json()["payout_date"] is None


def test_a_viewer_cannot_pay_out_a_loan(client_with_permissions, api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    r = client_with_permissions("loans:read").post(f"/loans/{loan['id']}/payout", json={"payout_date": PAYOUT})
    assert (r.status_code, r.json()) == (403, {"detail": "Missing permission loans:manage."})


def test_a_paid_out_loan_cannot_be_paid_out_again_nor_its_closing_reconciliation_removed(
    api, chart, ledger,
) -> None:
    loan = make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    pay(api, chart, "2026-03-15")
    pay(api, chart, PAYOUT, OWED_AT_PAYOUT)
    closing = payout(api, loan)["reconciliations"][-1]

    r = api.post(f"/loans/{loan['id']}/payout", json={"payout_date": PAYOUT})
    assert r.status_code == 409, r.text
    assert "already paid out on 2026-04-01" in r.json()["detail"]
    r = api.delete(f"/loans/{loan['id']}/reconciliations/{closing['id']}")
    assert r.status_code == 409, r.text
    assert "paid out" in r.json()["detail"]
    # Activity after the payout date is no longer the Loan's; on or before it is frozen.
    pay(api, chart, "2026-04-15")
    assert api.post("/journal-entries", json={
        "entry_date": PAYOUT, "summary": "Late fix",
        "lines": [{"account_id": chart["mortgage"], "amount": "1.00"}, {"account_id": chart["bank"], "amount": "-1.00"}],
    }).status_code == 422
    assert charges(api, chart)[-1] == (PAYOUT, "274.91")
