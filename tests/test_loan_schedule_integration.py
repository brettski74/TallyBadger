"""A Loan's schedule view (#384): actual activity to today, then the projected Amortization schedule.

The Elm St mortgage: $100,000 at 6% compounded semi-annually from 2026-01-15, taken on from the
lender's statement (the opening balance adjustment comes from opening balance equity), $639.81
a month from 2026-02-15. On-time charges are the lender's published figures (493.86, 493.14).
"""

from __future__ import annotations

import csv
import io
from datetime import date
from decimal import Decimal

import pytest

from fastapi import Depends

from tallybadger.api.routes import loans as loan_routes
from tallybadger.api.routes.ledger import get_ledger_service
from tallybadger.ledger.service import LedgerService
from tallybadger.loans.service import LoanService
from test_loan_interest_integration import pay
from test_loans_integration import (  # noqa: F401  (fixtures)
    api,
    chart,
    clean_database,
    ledger,
    loan_body,
    migrated_database,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def today(api):
    """``today(d)``: the schedule view's routes see ``d`` as today."""

    def set_today(d: date) -> None:
        def service(ledger: LedgerService = Depends(get_ledger_service)) -> LoanService:
            return LoanService(ledger, ledger.connection_factory, today=lambda: d)

        api.app.dependency_overrides[loan_routes.get_loan_service] = service

    yield set_today
    api.app.dependency_overrides.pop(loan_routes.get_loan_service, None)


def elm_st(api, chart) -> dict:
    """The Elm St Loan with two on-time payments."""
    r = api.post("/loans", json=loan_body(chart, adjustment_account_id=chart["equity"]))
    assert r.status_code == 201, r.text
    pay(api, chart, "2026-02-15")
    pay(api, chart, "2026-03-15")
    return r.json()


def schedule(api, loan_id: int) -> dict:
    r = api.get(f"/loans/{loan_id}/schedule")
    assert r.status_code == 200, r.text
    return r.json()


def test_actual_rows_list_the_loans_activity_with_the_balance_after_each(api, chart, today) -> None:
    loan = elm_st(api, chart)
    today(date(2026, 4, 1))
    rows = [
        (r["date"], r["kind"], r["amount"], r["balance"]) for r in schedule(api, loan["id"])["actual_rows"]
    ]
    assert rows == [
        ("2026-01-15", "reconciliation_adjustment", "100000.00", "100000.00"),
        ("2026-02-15", "interest_charge", "493.86", "100493.86"),
        ("2026-02-15", "payment", "-639.81", "99854.05"),
        ("2026-03-15", "interest_charge", "493.14", "100347.19"),
        ("2026-03-15", "payment", "-639.81", "99707.38"),
    ]


def test_unposted_interest_is_what_has_built_up_since_the_last_charge(api, chart, today) -> None:
    loan = elm_st(api, chart)
    today(date(2026, 4, 1))
    # 17 days on 99707.38 at the daily equivalent of 6% compounded semi-annually.
    assert schedule(api, loan["id"])["unposted_interest"] == "274.91"


def test_an_on_time_loan_projects_the_rest_of_the_lenders_schedule(api, chart, today) -> None:
    loan = elm_st(api, chart)
    today(date(2026, 3, 15))
    view = schedule(api, loan["id"])
    preview = api.post("/loans/preview", json={k: loan_body(chart)[k] for k in (
        "start_date", "maturity_date", "amortization_months", "compounding", "payment_frequency",
        "first_payment_date", "opening_balance", "annual_rate",
    )}).json()
    remaining = [r for r in preview["rows"] if r["date"] > "2026-03-15"]

    assert view["unposted_interest"] == "0.00"
    assert view["projected_rows"] == remaining
    assert view["projected_rows"][0]["date"] == "2026-04-15"
    assert view["projected_rows"][0]["interest"] == "492.42"
    assert view["balance_at_maturity"] == preview["balance_at_maturity"]


def test_year_subtotals_show_posted_and_projected_interest_separately(api, chart, today) -> None:
    loan = elm_st(api, chart)
    today(date(2026, 3, 15))
    view = schedule(api, loan["id"])
    projected_2026 = sum(
        (Decimal(r["interest"]) for r in view["projected_rows"] if r["date"].startswith("2026")), Decimal(0),
    )
    years = {y["year"]: (y["posted_interest"], y["projected_interest"]) for y in view["interest_by_year"]}

    assert list(years) == [2026, 2027, 2028, 2029, 2030, 2031]
    assert years[2026] == ("987.00", str(projected_2026))
    assert years[2027][0] == "0.00"
    assert Decimal(years[2027][1]) > 0


def test_unposted_interest_counts_toward_the_years_projected_interest(api, chart, today) -> None:
    loan = elm_st(api, chart)
    today(date(2026, 4, 1))
    view = schedule(api, loan["id"])
    projected_2026 = sum(
        (Decimal(r["interest"]) for r in view["projected_rows"] if r["date"].startswith("2026")), Decimal(0),
    )
    year = next(y for y in view["interest_by_year"] if y["year"] == 2026)
    assert Decimal(year["projected_interest"]) == projected_2026 + Decimal("274.91")
    # The projection starts from the balance owed today, interest built up included.
    first = view["projected_rows"][0]
    assert Decimal(first["balance"]) == Decimal("99707.38") + Decimal("274.91") - Decimal(first["principal"])


def test_after_a_loan_reconciliation_the_projection_starts_from_the_lenders_balance(api, chart, today) -> None:
    # The lender says 99,732.38 on 2026-03-15; the books said 99,707.38. The adjustment brings the
    # books to the lender's figure, so the projection runs from it (spec user story 42).
    loan = elm_st(api, chart)
    today(date(2026, 3, 15))
    r = api.post(f"/loans/{loan['id']}/reconciliations", json={
        "reconciled_on": "2026-03-15", "lender_balance": "99732.38",
    })
    assert r.status_code == 201, r.text
    view = schedule(api, loan["id"])

    assert view["actual_rows"][-1]["kind"] == "reconciliation_adjustment"
    assert view["actual_rows"][-1]["balance"] == "99732.38"
    assert view["unposted_interest"] == "0.00"
    # 99,732.38 x 0.4938622% = 492.54.
    assert [(r["date"], r["interest"], r["balance"]) for r in view["projected_rows"][:2]] == [
        ("2026-04-15", "492.54", "99585.11"),
        ("2026-05-15", "491.81", "99437.11"),
    ]


def test_after_a_loan_reconciliation_the_unposted_interest_runs_from_the_lenders_balance(
    api, chart, today,
) -> None:
    loan = elm_st(api, chart)
    today(date(2026, 3, 15))
    r = api.post(f"/loans/{loan['id']}/reconciliations", json={
        "reconciled_on": "2026-03-15", "lender_balance": "99732.38",
    })
    assert r.status_code == 201, r.text
    today(date(2026, 4, 1))
    view = schedule(api, loan["id"])
    # 17 days on 99,732.38 (vs 274.91 on the books' 99,707.38 before reconciling).
    assert view["unposted_interest"] == "274.98"
    first = view["projected_rows"][0]
    assert Decimal(first["balance"]) == Decimal("99732.38") + Decimal("274.98") - Decimal(first["principal"])


def test_a_loan_past_its_end_has_no_projected_rows_and_its_balance_at_maturity_is_the_actual_one(
    api, chart, today,
) -> None:
    loan = elm_st(api, chart)
    today(date(2031, 6, 1))
    view = schedule(api, loan["id"])
    assert view["projected_rows"] == []
    # No payments after March 2026 and no charges posted since: the interest since then is unposted.
    assert Decimal(view["balance_at_maturity"]) == Decimal("99707.38") + Decimal(view["unposted_interest"])


def test_the_csv_export_matches_the_json(api, chart, today) -> None:
    loan = elm_st(api, chart)
    today(date(2026, 4, 1))
    view = schedule(api, loan["id"])
    r = api.get(f"/loans/{loan['id']}/schedule", params={"format": "csv"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.text)))

    def section(name: str) -> list[dict]:
        return [row for row in rows if row["section"] == name]

    assert [(r["date"], r["kind"], r["description"], r["amount"], r["balance"]) for r in section("posted")] == [
        (a["date"], a["kind"], a["description"], a["amount"], a["balance"]) for a in view["actual_rows"]
    ]
    assert [
        (r["date"], r["kind"], r["payment"], r["interest"], r["principal"], r["balance"]) for r in section("projected")
    ] == [
        (p["date"], p["kind"], p["payment"], p["interest"], p["principal"], p["balance"]) for p in view["projected_rows"]
    ]
    assert [(r["date"], r["interest"]) for r in section("unposted_interest")] == [
        (view["as_of"], view["unposted_interest"]),
    ]
    assert [(r["date"], r["kind"], r["interest"]) for r in section("year_interest")] == [
        (str(y["year"]), kind, value)
        for y in view["interest_by_year"]
        for kind, value in (
            ("posted", y["posted_interest"]),
            ("unposted", y["projected_interest"]),
            ("projected", str(Decimal(y["posted_interest"]) + Decimal(y["projected_interest"]))),
        )
    ]
    assert [(r["date"], r["balance"]) for r in section("balance_at_maturity")] == [
        (loan["maturity_date"], view["balance_at_maturity"]),
    ]


def test_an_unknown_loan_is_404(api) -> None:
    r = api.get("/loans/999/schedule")
    assert r.status_code == 404
    assert "loan 999" in r.json()["detail"]


def test_the_schedule_needs_loans_read(client_with_permissions, chart, ledger) -> None:
    r = client_with_permissions("journal-entries:read").get("/loans/1/schedule")
    assert (r.status_code, r.json()) == (403, {"detail": "Missing permission loans:read."})
    r = client_with_permissions("journal-entries:read").get("/loans/1/schedule", params={"format": "csv"})
    assert (r.status_code, r.json()) == (403, {"detail": "Missing permission loans:read."})


def test_the_projection_applies_known_future_rate_and_payment_changes(api, chart, today) -> None:
    # #385: 7% from April 15th (held), then $700.00 a month from May 15th.
    loan = elm_st(api, chart)
    for change in ({"effective_date": "2026-04-15", "annual_rate": "7"},
                   {"effective_date": "2026-05-15", "payment": "700.00"}):
        assert api.post(f"/loans/{loan['id']}/changes", json=change).status_code == 201
    today(date(2026, 3, 15))
    rows = [(r["date"], r["payment"], r["interest"], r["balance"]) for r in schedule(api, loan["id"])["projected_rows"]]
    assert rows[:2] == [
        # April 15th's charge is for the days before the change: still 6%.
        ("2026-04-15", "639.81", "492.42", "99559.99"),
        # 99559.99 x 0.5750039% (7% compounded semi-annually, monthly) = 572.47.
        ("2026-05-15", "700.00", "572.47", "99432.46"),
    ]
