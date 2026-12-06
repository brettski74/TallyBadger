"""Renew (#387): the closing Loan reconciliation and the Renewal, through the real API.

The Elm St mortgage here is a short one: $100,000 advanced 2026-01-15 at 6% compounded
semi-annually, $639.81 a month from 2026-02-15, maturing 2026-04-15 after three payments.
The lender's balance at maturity is taken as the truth, whatever the books say.
"""

from __future__ import annotations

from datetime import date

import pytest
from fastapi import Depends

from tallybadger.api.routes import loans as loan_routes
from tallybadger.api.routes.ledger import get_ledger_service
from tallybadger.ledger.models import PartyCreate
from tallybadger.ledger.service import LedgerService
from tallybadger.loans.service import LoanService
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
def today(api):
    """``today(d)``: the Loan routes see ``d`` as today."""

    def set_today(d: date) -> None:
        def service(ledger: LedgerService = Depends(get_ledger_service)) -> LoanService:
            return LoanService(ledger, ledger.connection_factory, today=lambda: d)

        api.app.dependency_overrides[loan_routes.get_loan_service] = service

    yield set_today
    api.app.dependency_overrides.pop(loan_routes.get_loan_service, None)


def matured_elm_st(api, chart, ledger) -> dict:
    loan = make_loan(api, chart, ledger, maturity_date="2026-04-15")
    for day in ("2026-02-15", "2026-03-15", "2026-04-15"):
        pay(api, chart, day)
    return loan


def renew(api, loan: dict, expect: int = 201, **overrides) -> dict:
    body = {
        "lender_balance": "99000.00",
        "annual_rate": "4.5",
        "maturity_date": "2031-04-15",
        "first_payment_date": "2026-05-15",
        **overrides,
    }
    r = api.post(f"/loans/{loan['id']}/renew", json=body)
    assert r.status_code == expect, r.text
    return r.json()


def get(api, loan_id: int) -> dict:
    r = api.get(f"/loans/{loan_id}")
    assert r.status_code == 200, r.text
    return r.json()


def test_a_loan_offers_its_renewal_defaults(api, chart, ledger) -> None:
    loan = matured_elm_st(api, chart, ledger)

    assert get(api, loan["id"])["renewal_defaults"] == {
        "maturity_date": "2026-07-15",  # the same three-month term again
        "first_payment_date": "2026-05-15",
        "amortization_months": 297,
        "new_account_name": "Mortgage - 12 Elm St from 2026-04-15",
    }


def test_renew_reusing_the_account_closes_the_maturing_loan_and_opens_the_renewal_after_it(
    api, chart, ledger, today,
) -> None:
    loan = matured_elm_st(api, chart, ledger)
    today(date(2026, 5, 1))
    renewal = renew(api, loan, account="reuse", payment="700.00")

    old = get(api, loan["id"])
    closing = old["reconciliations"][-1]
    assert (closing["reconciled_on"], closing["lender_balance"]) == ("2026-04-15", "99000.00")
    assert (old["status"], old["current_balance"]) == ("matured", "99000.00")

    assert renewal["liability_account_id"] == chart["mortgage"]
    assert (renewal["start_date"], renewal["maturity_date"], renewal["status"]) == (
        "2026-04-15", "2031-04-15", "active",
    )
    opening = renewal["reconciliations"]
    assert [(r["reconciled_on"], r["lender_balance"], r["adjustment_amount"]) for r in opening] == [
        ("2026-04-15", "99000.00", "0.00"),
    ]
    assert (renewal["current_rate"], renewal["current_payment"]) == ("4.500000", "700.00")
    # Filled in from the maturing Loan: lender, accounts, frequency, compounding, policy, and
    # the amortization left after three months of 300.
    assert (renewal["lender_party_id"], renewal["interest_account_id"]) == (chart["lender"], chart["interest"])
    assert (renewal["payment_frequency"], renewal["compounding"], renewal["rate_change_policy"]) == (
        "monthly", "semi_annual", "held",
    )
    assert renewal["amortization_months"] == 297
    assert renewal["name"] == "Elm St mortgage"


def test_renew_onto_a_new_account_transfers_the_balance_and_leaves_the_old_account_at_zero(
    api, chart, ledger, today,
) -> None:
    loan = matured_elm_st(api, chart, ledger)
    today(date(2026, 5, 1))
    renewal = renew(api, loan, account="new", new_account_name="Mortgage - 12 Elm St (2026)")

    assert renewal["liability_account_name"] == "Mortgage - 12 Elm St (2026)"
    assert renewal["liability_account_id"] != chart["mortgage"]
    assert (renewal["start_date"], renewal["current_balance"]) == ("2026-04-15", "99000.00")
    assert [(r["reconciled_on"], r["lender_balance"], r["adjustment_amount"]) for r in renewal["reconciliations"]] == [
        ("2026-04-15", "99000.00", "0.00"),
    ]
    old = get(api, loan["id"])
    assert old["current_balance"] == "0.00"
    assert old["reconciliations"][-1]["lender_balance"] == "99000.00"

    r = api.get("/journal-entries", params={"account_ids": renewal["liability_account_id"]})
    [transfer] = r.json()
    entry = api.get(f"/journal-entries/{transfer['id']}").json()
    assert (entry["entry_date"], entry["loan_entry_kind"], entry["loan_id"]) == (
        "2026-04-15", "balance_transfer", renewal["id"],
    )
    assert sorted((line["account_id"], line["amount"]) for line in entry["lines"]) == sorted([
        (chart["mortgage"], "99000.00"), (renewal["liability_account_id"], "-99000.00"),
    ])


def test_the_account_choice_defaults_to_reuse_for_the_same_lender_and_new_for_another(
    api, chart, ledger, today,
) -> None:
    other_bank = ledger.create_party(PartyCreate(name="Second Bank", role="vendor")).id
    loan = matured_elm_st(api, chart, ledger)
    today(date(2026, 5, 1))
    switched = renew(api, loan, lender_party_id=other_bank)
    assert switched["lender_party_id"] == other_bank
    assert switched["liability_account_id"] != chart["mortgage"]
    assert switched["liability_account_name"] == "Mortgage - 12 Elm St from 2026-04-15"


def test_the_account_choice_defaults_to_reuse_for_the_same_lender(api, chart, ledger, today) -> None:
    loan = matured_elm_st(api, chart, ledger)
    today(date(2026, 5, 1))
    assert renew(api, loan)["liability_account_id"] == chart["mortgage"]


def test_the_account_choice_can_be_overridden_to_reuse_for_another_lender(api, chart, ledger, today) -> None:
    other_bank = ledger.create_party(PartyCreate(name="Second Bank", role="vendor")).id
    loan = matured_elm_st(api, chart, ledger)
    today(date(2026, 5, 1))
    renewal = renew(api, loan, lender_party_id=other_bank, account="reuse")
    assert (renewal["lender_party_id"], renewal["liability_account_id"]) == (other_bank, chart["mortgage"])


def test_the_renewal_and_its_predecessor_link_to_each_other(api, chart, ledger, today) -> None:
    loan = matured_elm_st(api, chart, ledger)
    today(date(2026, 4, 15))
    renewal = renew(api, loan, name="Elm St mortgage 2026")
    assert (renewal["predecessor_loan_id"], renewal["predecessor_loan_name"]) == (loan["id"], "Elm St mortgage")
    old = get(api, loan["id"])
    assert (old["renewal_loan_id"], old["renewal_loan_name"]) == (renewal["id"], "Elm St mortgage 2026")
    # Renewed on its maturity date, the maturing Loan is matured already.
    assert old["status"] == "matured"


def test_the_closing_reconciliation_of_a_renewed_loan_cant_be_removed(api, chart, ledger, today) -> None:
    loan = matured_elm_st(api, chart, ledger)
    today(date(2026, 5, 1))
    renew(api, loan, name="Elm St mortgage 2026")
    closing = get(api, loan["id"])["reconciliations"][-1]
    r = api.delete(f"/loans/{loan['id']}/reconciliations/{closing['id']}")
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == (
        'the closing Loan reconciliation of Loan "Elm St mortgage" on 2026-04-15 can\'t be removed: '
        'Loan "Elm St mortgage 2026" renewed it'
    )
    assert get(api, loan["id"])["reconciliations"][-1]["id"] == closing["id"]


def test_a_loan_cant_be_renewed_before_maturity_or_twice(api, chart, ledger, today) -> None:
    loan = matured_elm_st(api, chart, ledger)
    today(date(2026, 4, 14))
    r = renew(api, loan, expect=422)
    assert r["detail"] == 'Loan "Elm St mortgage" matures on 2026-04-15: it can\'t be renewed before then'
    assert len(get(api, loan["id"])["reconciliations"]) == 1
    today(date(2026, 5, 1))
    renew(api, loan, name="Elm St mortgage 2026")
    r = renew(api, loan, expect=409)
    assert r["detail"] == 'Loan "Elm St mortgage" is already renewed by Loan "Elm St mortgage 2026"'


def test_invalid_renewal_terms_are_refused_and_nothing_is_recorded(api, chart, ledger, today) -> None:
    loan = matured_elm_st(api, chart, ledger)
    today(date(2026, 5, 1))
    r = renew(api, loan, first_payment_date="2026-04-01", account="new", expect=422)
    assert r["detail"].startswith('Renewal of Loan "Elm St mortgage": first_payment_date 2026-04-01 must be after')
    old = get(api, loan["id"])
    assert (len(old["reconciliations"]), old["renewal_loan_id"]) == (1, None)
    assert [a["name"] for a in api.get("/accounts").json() if a["type"] == "liability"] == [
        "Mortgage - 12 Elm St", "Mortgage - 9 Oak Ave",
    ]


def test_payments_after_a_reused_accounts_maturity_charge_interest_to_the_renewal(
    api, chart, ledger, today,
) -> None:
    loan = matured_elm_st(api, chart, ledger)
    today(date(2026, 5, 1))
    renewal = renew(api, loan, account="reuse", payment="700.00")
    pay(api, chart, "2026-05-15", "700.00")
    today(date(2026, 6, 1))
    def charge_dates(loan_id: int) -> list[str]:
        rows = api.get(f"/loans/{loan_id}/schedule").json()["actual_rows"]
        return [row["date"] for row in rows if row["kind"] == "interest_charge"]

    assert charge_dates(renewal["id"])[-1] == "2026-05-15"
    assert charge_dates(loan["id"])[-1] == "2026-04-15"


def test_a_viewer_cannot_renew(client_with_permissions, api, chart, ledger) -> None:
    loan = matured_elm_st(api, chart, ledger)
    r = client_with_permissions("loans:read").post(f"/loans/{loan['id']}/renew", json={})
    assert (r.status_code, r.json()) == (403, {"detail": "Missing permission loans:manage."})


def test_a_renewed_loans_maturity_cant_be_corrected(api, chart, ledger, today) -> None:
    loan = matured_elm_st(api, chart, ledger)
    today(date(2026, 5, 1))
    renew(api, loan, account="new", name="Elm St mortgage 2026")
    r = api.patch(f"/loans/{loan['id']}", json={"maturity_date": "2026-06-15"})
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == (
        'Loan "Elm St mortgage" was renewed by Loan "Elm St mortgage 2026" at its maturity: '
        "its maturity date can't change"
    )


def test_the_renewal_keeps_the_maturing_loans_odd_days_method_unless_told_otherwise(
    api, chart, ledger, today,
) -> None:
    loan = make_loan(api, chart, ledger, maturity_date="2026-04-15", odd_days_method="compound")
    for day in ("2026-02-15", "2026-03-15", "2026-04-15"):
        pay(api, chart, day)
    today(date(2026, 5, 1))
    assert renew(api, loan, account="reuse")["odd_days_method"] == "compound"


def test_the_renewal_can_change_the_odd_days_method(api, chart, ledger, today) -> None:
    loan = make_loan(api, chart, ledger, maturity_date="2026-04-15", odd_days_method="compound")
    for day in ("2026-02-15", "2026-03-15", "2026-04-15"):
        pay(api, chart, day)
    today(date(2026, 5, 1))
    assert renew(api, loan, account="reuse", odd_days_method="simple")["odd_days_method"] == "simple"
