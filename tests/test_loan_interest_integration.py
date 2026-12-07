"""Payments post Interest charges (#381, ADR-0007): the posting hook through the real journal and import routes.

The Elm St mortgage: $100,000 advanced 2026-01-15 at 6% compounded semi-annually, $639.81 a
month from 2026-02-15. On-time charges are the lender's published figures (493.86, 493.14, ...).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from fastapi import Depends
from psycopg import connect

from tallybadger.api.routes import import_csv as import_routes
from tallybadger.audit import Actor
from tallybadger.auth.access import request_actor
from tallybadger.ledger.service import LedgerService
from tallybadger.loans.models import LoanCreate
from tallybadger.loans.service import LoanService
from test_capture_review_integration import user_client  # noqa: F401  (fixture)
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


def make_loan(api, chart, ledger, **overrides) -> dict:
    """The Elm St Loan, its advance posted by the owner into the lawyer's trust account."""
    post_entry(ledger, overrides.get("start_date", "2026-01-15"), chart["trust"], "100000.00", chart["mortgage"])
    r = api.post("/loans", json=loan_body(chart, **overrides))
    assert r.status_code == 201, r.text
    return r.json()


def pay(api, chart, entry_date: str, amount: str = "639.81") -> dict:
    """A mortgage payment from chequing, posted through the journal form's route."""
    r = api.post("/journal-entries", json={
        "entry_date": entry_date, "summary": "Mortgage payment",
        "lines": [
            {"account_id": chart["mortgage"], "amount": amount},
            {"account_id": chart["bank"], "amount": f"-{amount}"},
        ],
    })
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def importer(api, ledger: LedgerService):
    """``importer(rows)``: post (date, amount) mortgage payments as one CSV import batch; returns its id."""

    def acting(actor: Actor = Depends(request_actor)) -> LedgerService:
        return ledger.acting_as(actor)

    import_routes_override = import_routes.get_ledger_service
    api.app.dependency_overrides[import_routes_override] = acting
    count = iter(range(1, 100))

    def run(rows: list[tuple[str, str]], expect: int = 200):
        csv_text = "date,summary,dr,cr,amount\n" + "".join(
            f"{d},Mortgage payment,Mortgage - 12 Elm St,Chequing,{amount}\n" for d, amount in rows
        )
        r = api.post("/imports/csv/execute", json={
            "csv_text": csv_text, "basename": f"bank-{next(count)}.csv", "has_header_row": True,
            "columns": [
                {"attribute_name": "date", "data_type": "date", "date_format": "YYYY-MM-DD"},
                {"attribute_name": "summary", "data_type": "string"},
                {"attribute_name": "dr-account", "data_type": "string"},
                {"attribute_name": "cr-account", "data_type": "string"},
                {"attribute_name": "amount", "data_type": "numeric"},
            ],
        })
        assert r.status_code == expect, r.text
        return r.json()

    yield run
    api.app.dependency_overrides.pop(import_routes_override, None)


def charges(api, chart) -> list[tuple[str, str]]:
    """(date, amount) of every posting to the interest expense account, oldest first."""
    r = api.get("/journal-entries", params={"account_ids": chart["interest"], "limit": 200})
    assert r.status_code == 200, r.text
    return sorted((e["entry_date"], e["amount"]) for e in r.json())


def test_a_payment_through_the_journal_route_posts_the_interest_charges_due_up_to_its_date(api, chart, ledger) -> None:
    make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    assert charges(api, chart) == [("2026-02-15", "493.86")]
    pay(api, chart, "2026-03-15")
    assert charges(api, chart) == [("2026-02-15", "493.86"), ("2026-03-15", "493.14")]


def charge_entries(api, chart) -> list[dict]:
    r = api.get("/journal-entries", params={"account_ids": chart["interest"], "limit": 200})
    return [api.get(f"/journal-entries/{e['id']}").json() for e in sorted(r.json(), key=lambda e: e["entry_date"])]


def _fifteenths_through(today: date) -> int:
    """Scheduled dates (the 15th) from 2026-02-15 through ``today``."""
    months = (today.year - 2026) * 12 + today.month - 2
    return months + (1 if today.day >= 15 else 0)


def test_charges_are_never_posted_after_today(api, chart, ledger) -> None:
    make_loan(api, chart, ledger, maturity_date="2050-01-15")
    pay(api, chart, "2049-06-15")
    posted = charges(api, chart)
    today = date.today()
    assert len(posted) == _fifteenths_through(today)
    assert max(d for d, _ in posted) <= today.isoformat()


def test_a_payment_imported_through_csv_posts_the_interest_charges_due(api, chart, ledger, importer) -> None:
    make_loan(api, chart, ledger)
    importer([("2026-02-15", "639.81"), ("2026-03-15", "639.81")])
    assert charges(api, chart) == [("2026-02-15", "493.86"), ("2026-03-15", "493.14")]


def _three_payments(api, chart, ledger) -> dict:
    make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    march = pay(api, chart, "2026-03-15")
    pay(api, chart, "2026-04-15")
    assert charges(api, chart) == [
        ("2026-02-15", "493.86"), ("2026-03-15", "493.14"), ("2026-04-15", "492.42"),
    ]
    return march


def test_editing_an_earlier_payment_recomputes_the_later_charges(api, chart, ledger) -> None:
    march = _three_payments(api, chart, ledger)
    r = api.put(f"/journal-entries/{march['id']}", json={
        "entry_date": "2026-03-20", "summary": "Mortgage payment (late)",
        "lines": [
            {"account_id": chart["mortgage"], "amount": "639.81"},
            {"account_id": chart["bank"], "amount": "-639.81"},
        ],
    })
    assert r.status_code == 200, r.text
    # April's period now holds the late payment: daily basis (worked in the calc unit tests).
    assert charges(api, chart) == [
        ("2026-02-15", "493.86"), ("2026-03-15", "493.14"), ("2026-04-15", "502.06"),
    ]


def test_deleting_an_earlier_payment_recomputes_the_later_charges(api, chart, ledger) -> None:
    march = _three_payments(api, chart, ledger)
    assert api.delete(f"/journal-entries/{march['id']}").status_code == 204
    # A missed payment: April's quiet period is charged on the higher balance.
    assert charges(api, chart) == [
        ("2026-02-15", "493.86"), ("2026-03-15", "493.14"), ("2026-04-15", "495.58"),
    ]


def test_unloading_an_import_batch_recomputes_the_later_charges(api, chart, ledger, importer) -> None:
    make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    batch = importer([("2026-03-15", "639.81")])
    pay(api, chart, "2026-04-15")
    assert charges(api, chart)[-1] == ("2026-04-15", "492.42")
    assert api.delete(f"/import-batches/{batch['import_batch_id']}").status_code == 204
    assert charges(api, chart) == [
        ("2026-02-15", "493.86"), ("2026-03-15", "493.14"), ("2026-04-15", "495.58"),
    ]


def test_loan_owned_entries_are_marked_and_refused_by_journal_edit_and_delete(api, chart, ledger) -> None:
    make_loan(api, chart, ledger)
    pay(api, chart, "2026-02-15")
    [charge] = charge_entries(api, chart)
    assert (charge["loan_name"], charge["loan_entry_kind"], charge["summary"]) == (
        "Elm St mortgage", "interest_charge", "Interest charge: Elm St mortgage",
    )
    assert charge["loan_id"] is not None
    put = api.put(f"/journal-entries/{charge['id']}", json={
        "entry_date": "2026-02-15", "summary": "Fiddled",
        "lines": [
            {"account_id": chart["interest"], "amount": "1.00"},
            {"account_id": chart["mortgage"], "amount": "-1.00"},
        ],
    })
    assert put.status_code == 409, put.text
    assert 'Loan "Elm St mortgage"' in put.json()["detail"]
    delete = api.delete(f"/journal-entries/{charge['id']}")
    assert delete.status_code == 409, delete.text
    assert 'Loan "Elm St mortgage"' in delete.json()["detail"]
    assert charges(api, chart) == [("2026-02-15", "493.86")]


def test_the_opening_reconciliation_adjustment_is_loan_owned(api, chart, ledger) -> None:
    r = api.post("/loans", json=loan_body(chart, adjustment_account_id=chart["equity"]))
    assert r.status_code == 201, r.text
    entry_id = r.json()["reconciliations"][0]["adjustment_entry_id"]
    entry = api.get(f"/journal-entries/{entry_id}").json()
    assert (entry["loan_name"], entry["loan_entry_kind"]) == ("Elm St mortgage", "reconciliation_adjustment")
    assert api.delete(f"/journal-entries/{entry_id}").status_code == 409


def test_a_line_on_or_before_the_latest_reconciliation_is_refused(api, chart, ledger) -> None:
    make_loan(api, chart, ledger)
    r = api.post("/journal-entries", json={
        "entry_date": "2026-01-15", "summary": "Payment on the day of the opening reconciliation",
        "lines": [
            {"account_id": chart["mortgage"], "amount": "100.00"},
            {"account_id": chart["bank"], "amount": "-100.00"},
        ],
    })
    assert r.status_code == 422, r.text
    assert 'Loan "Elm St mortgage" is reconciled to 2026-01-15' in r.json()["detail"]
    assert "2026-01-15" in r.json()["detail"]
    advance = api.get("/journal-entries", params={"account_ids": chart["trust"]}).json()[0]
    assert api.delete(f"/journal-entries/{advance['id']}").status_code == 422


def test_a_journal_only_user_posts_a_payment_and_the_charges_are_attributed_to_them(
    chart, ledger, user_client, integration_db_url,
) -> None:
    post_entry(ledger, "2026-01-15", chart["trust"], "100000.00", chart["mortgage"])
    LoanService(ledger, ledger.connection_factory).create(LoanCreate(**loan_body(chart)))
    jo = user_client("jo.bookkeeper", ["journal-entries:create", "journal-entries:read", "accounts:read"])
    assert jo.get("/loans").status_code == 403
    r = jo.post("/journal-entries", json={
        "entry_date": "2026-02-15", "summary": "Mortgage payment",
        "lines": [
            {"account_id": chart["mortgage"], "amount": "639.81"},
            {"account_id": chart["bank"], "amount": "-639.81"},
        ],
    })
    assert r.status_code == 201, r.text
    with connect(integration_db_url) as conn:
        rows = conn.execute(
            "SELECT entry_date, created_by, created_via FROM journal_entries WHERE loan_entry_kind = 'interest_charge'"
        ).fetchall()
    assert rows == [(date(2026, 2, 15), "jo.bookkeeper", "desk key")]
