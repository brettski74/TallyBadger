"""Post interest to date on demand (#382): ``POST /loans/{id}/interest-charges`` with ``as_of``.

The Elm St mortgage from ``test_loan_interest_integration``. A month-end charge on 2026-02-28
splits February 15th to March 15th: 13 days (210.47), then 15 days (243.40), together the
whole 28 days on the daily basis (worked in the calc unit tests).
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from tallybadger.loans.models import LoanCreate
from tallybadger.loans.service import LoanService
from test_capture_review_integration import user_client  # noqa: F401  (fixture)
from test_loan_interest_integration import charges, make_loan, pay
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


def post_interest(api, loan_id: int, as_of: str, expect: int = 200):
    r = api.post(f"/loans/{loan_id}/interest-charges", json={"as_of": as_of})
    assert r.status_code == expect, r.text
    return r.json()


def test_an_on_demand_charge_posts_every_charge_due_up_to_as_of_with_a_partial_one_on_it(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    out = post_interest(api, loan["id"], "2026-02-28")
    assert out["id"] == loan["id"]
    assert charges(api, chart) == [("2026-02-15", "493.86"), ("2026-02-28", "210.47")]


def test_an_on_demand_charge_catches_up_the_regular_charges_before_it(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    post_interest(api, loan["id"], "2026-03-15")
    # No payments: February 15th and March 15th are quiet whole periods at the periodic rate.
    assert charges(api, chart) == [("2026-02-15", "493.86"), ("2026-03-15", "496.30")]


def test_posting_to_the_same_date_again_changes_nothing(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    post_interest(api, loan["id"], "2026-02-28")
    post_interest(api, loan["id"], "2026-02-28")
    assert charges(api, chart) == [("2026-02-15", "493.86"), ("2026-02-28", "210.47")]


def test_a_later_payment_posts_only_the_remainder_of_the_period(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    post_interest(api, loan["id"], "2026-02-28")
    pay(api, chart, "2026-03-15")
    assert charges(api, chart) == [
        ("2026-02-15", "493.86"), ("2026-02-28", "210.47"), ("2026-03-15", "243.40"),
    ]


def test_an_on_demand_charge_inside_already_charged_periods_splits_the_later_charge(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    pay(api, chart, "2026-03-15")
    post_interest(api, loan["id"], "2026-02-28")
    assert charges(api, chart) == [
        ("2026-02-15", "493.86"), ("2026-02-28", "210.47"), ("2026-03-15", "243.40"),
    ]


def test_an_on_demand_charge_survives_an_earlier_payment_being_edited(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    february = pay(api, chart, "2026-02-15")
    post_interest(api, loan["id"], "2026-02-28")
    assert api.delete(f"/journal-entries/{february['id']}").status_code == 204
    # Without February's payment the 13 days run on 100493.86; the on-demand date is kept.
    assert [d for d, _ in charges(api, chart)] == ["2026-02-15", "2026-02-28"]


def test_an_as_of_after_today_is_refused(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    r = api.post(f"/loans/{loan['id']}/interest-charges", json={"as_of": tomorrow})
    assert r.status_code == 422, r.text
    assert "after today" in r.json()["detail"]
    assert charges(api, chart) == []


def test_an_as_of_on_or_before_the_latest_reconciliation_is_refused(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger)
    r = api.post(f"/loans/{loan['id']}/interest-charges", json={"as_of": "2026-01-15"})
    assert r.status_code == 422, r.text
    assert 'Loan "Elm St mortgage" is reconciled to 2026-01-15' in r.json()["detail"]


def test_an_as_of_after_the_loan_ends_is_refused(api, chart, ledger) -> None:
    loan = make_loan(api, chart, ledger, maturity_date="2026-06-15")
    r = api.post(f"/loans/{loan['id']}/interest-charges", json={"as_of": "2026-06-16"})
    assert r.status_code == 422, r.text
    assert "2026-06-15" in r.json()["detail"]


def test_an_unknown_loan_is_404(api, chart) -> None:
    assert api.post("/loans/999999/interest-charges", json={"as_of": "2026-02-28"}).status_code == 404


def test_posting_interest_needs_loans_manage(chart, ledger, user_client) -> None:
    post_entry(ledger, "2026-01-15", chart["trust"], "100000.00", chart["mortgage"])
    loan = LoanService(ledger, ledger.connection_factory).create(LoanCreate(**loan_body(chart)))
    viewer = user_client("vi.viewer", ["loans:read", "journal-entries:read", "accounts:read"])
    r = viewer.post(f"/loans/{loan.id}/interest-charges", json={"as_of": "2026-02-28"})
    assert r.status_code == 403, r.text
    assert "loans:manage" in r.text
