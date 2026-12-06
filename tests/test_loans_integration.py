"""Loans API (#380): create a Loan, preview its Amortization schedule, list and read Loans."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from psycopg import connect
from psycopg.rows import dict_row

from tallybadger.api.routes import ledger as ledger_routes
from tallybadger.audit import Actor
from tallybadger.auth.access import request_actor
from tallybadger.ledger.models import AccountCreate, JournalEntryWrite, JournalLineIn, PartyCreate
from tallybadger.ledger.service import LedgerService
from tallybadger.main import app

pytestmark = pytest.mark.integration


@pytest.fixture(scope="session", autouse=True)
def migrated_database(integration_db_url: str) -> None:
    from tallybadger.db_migrations import apply_sql_migrations

    apply_sql_migrations(integration_db_url)


@pytest.fixture(autouse=True)
def clean_database(integration_db_url: str) -> Iterator[None]:
    with connect(integration_db_url) as conn:
        with conn.transaction():
            conn.execute(
                """
                TRUNCATE TABLE loan_reconciliations, loan_changes, loans, settlement_allocations,
                  accrual_obligations, journal_entry_attachments, attachments, journal_lines,
                  journal_entries, import_batches, accrual_plans, cheques, party_match_patterns,
                  parties, accounts
                RESTART IDENTITY CASCADE
                """
            )
            conn.execute("INSERT INTO ledger_settings (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
    yield


@pytest.fixture
def ledger(integration_db_url: str) -> Iterator[LedgerService]:
    @contextmanager
    def factory():
        with connect(integration_db_url, row_factory=dict_row) as conn:
            yield conn

    service = LedgerService(connection_factory=factory)

    def acting(actor: Actor = Depends(request_actor)) -> LedgerService:
        return service.acting_as(actor)

    app.dependency_overrides[ledger_routes.get_ledger_service] = acting
    yield service
    app.dependency_overrides.pop(ledger_routes.get_ledger_service, None)


@pytest.fixture
def chart(ledger: LedgerService) -> dict[str, int]:
    def account(name: str, type_: str) -> int:
        return ledger.create_account(AccountCreate(name=name, type=type_)).id

    return {
        "mortgage": account("Mortgage - 12 Elm St", "liability"),
        "mortgage2": account("Mortgage - 9 Oak Ave", "liability"),
        "interest": account("Mortgage interest", "expense"),
        "bank": account("Chequing", "asset"),
        "trust": account("Lawyer trust", "asset"),
        "equity": account("Opening balance equity", "equity"),
        "lender": ledger.create_party(PartyCreate(name="First Bank", role="vendor")).id,
    }


@pytest.fixture
def api(http_client: TestClient, ledger: LedgerService) -> TestClient:
    return http_client


def terms(**overrides) -> dict:
    base = {
        "start_date": "2026-01-15",
        "maturity_date": "2031-01-15",
        "amortization_months": 300,
        "compounding": "semi_annual",
        # The Loan tests' hand-checked odd-days figures are worked out with the compounding
        # formula; the default (simple) has its own tests in test_loan_odd_days_integration.
        "odd_days_method": "compound",
        "payment_frequency": "monthly",
        "first_payment_date": "2026-02-15",
        "opening_balance": "100000.00",
        "annual_rate": "6",
    }
    base.update(overrides)
    return base


def loan_body(chart: dict[str, int], **overrides) -> dict:
    base = {
        "name": "Elm St mortgage",
        "lender_party_id": chart["lender"],
        "liability_account_id": chart["mortgage"],
        "interest_account_id": chart["interest"],
        **terms(),
    }
    base.update(overrides)
    return base


def post_entry(ledger: LedgerService, entry_date: str, account: int, amount: str, other: int) -> None:
    ledger.create_entry(JournalEntryWrite(
        entry_date=entry_date, summary="Activity",
        lines=[
            JournalLineIn(account_id=account, amount=Decimal(amount)),
            JournalLineIn(account_id=other, amount=-Decimal(amount)),
        ],
    ))


def entry_count(integration_db_url: str) -> int:
    with connect(integration_db_url) as conn:
        return conn.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0]


# --- preview -------------------------------------------------------------------------------


def test_preview_returns_the_standard_payment_and_the_schedule_and_writes_nothing(
    api, chart, integration_db_url,
) -> None:
    r = api.post("/loans/preview", json=terms())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["standard_payment"] == "639.81" and body["payment"] == "639.81"
    assert body["rows"][0] == {
        "date": "2026-02-15", "kind": "payment", "payment": "639.81", "interest": "493.86",
        "principal": "145.95", "balance": "99854.05",
    }
    assert len(body["rows"]) == 60 and body["balance_at_maturity"] == "89836.47"
    assert api.get("/loans").json()["loans"] == []
    assert entry_count(integration_db_url) == 0


def test_preview_uses_the_lenders_payment_when_given(api, chart) -> None:
    body = api.post("/loans/preview", json=terms(payment="700.00")).json()
    assert body["standard_payment"] == "639.81" and body["payment"] == "700.00"
    assert body["rows"][0]["principal"] == "206.14"


def test_preview_refuses_inconsistent_terms(api, chart) -> None:
    r = api.post("/loans/preview", json=terms(payment_frequency="semi_monthly"))
    assert r.status_code == 422
    assert "second_payment_day" in r.text
    r = api.post("/loans/preview", json=terms(maturity_date="2026-01-01"))
    assert r.status_code == 422 and "2026-01-01" in r.text


# --- create --------------------------------------------------------------------------------


def test_create_a_new_advance_loan_records_its_opening_change_and_reconciliation_without_posting_the_advance(
    api, chart, ledger, integration_db_url,
) -> None:
    # The owner posted the advance themselves, into the lawyer's trust account.
    post_entry(ledger, "2026-01-15", chart["trust"], "100000.00", chart["mortgage"])
    r = api.post("/loans", json=loan_body(
        chart, advance_date="2026-01-15", original_principal="100000.00", payment="640.00",
    ))
    assert r.status_code == 201, r.text
    loan = r.json()
    assert loan["status"] == "active"
    assert (loan["lender_name"], loan["liability_account_name"], loan["interest_account_name"]) == (
        "First Bank", "Mortgage - 12 Elm St", "Mortgage interest",
    )
    assert [(c["effective_date"], c["annual_rate"], c["payment"]) for c in loan["changes"]] == [
        ("2026-01-15", "6.000000", "640.00"),
    ]
    [opening] = loan["reconciliations"]
    assert (opening["reconciled_on"], opening["lender_balance"], opening["adjustment_amount"]) == (
        "2026-01-15", "100000.00", "0.00",
    )
    assert opening["adjustment_entry_id"] is None
    assert (loan["current_rate"], loan["current_payment"], loan["current_balance"]) == (
        "6.000000", "640.00", "100000.00",
    )
    assert entry_count(integration_db_url) == 1


def test_create_without_a_payment_stores_the_standard_payment(api, chart, ledger) -> None:
    post_entry(ledger, "2026-01-15", chart["trust"], "100000.00", chart["mortgage"])
    loan = api.post("/loans", json=loan_body(chart)).json()
    assert loan["changes"][0]["payment"] == "639.81"


def test_an_opening_difference_without_an_adjustment_account_is_refused_with_the_difference(
    api, chart, integration_db_url,
) -> None:
    r = api.post("/loans", json=loan_body(chart, advance_date="2026-01-15", original_principal="100000.00"))
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "opening_difference"
    assert (detail["account_balance"], detail["opening_balance"], detail["difference"]) == (
        "0.00", "100000.00", "100000.00",
    )
    assert "Mortgage - 12 Elm St" in detail["message"]
    assert api.get("/loans").json()["loans"] == []
    assert entry_count(integration_db_url) == 0


def test_an_existing_balance_loan_posts_the_opening_adjustment_to_the_chosen_account(api, chart, ledger) -> None:
    # Years of unsplit payments: the books say 180,000 is owed, the lender's statement 172,345.67.
    post_entry(ledger, "2020-06-01", chart["equity"], "200000.00", chart["mortgage"])
    post_entry(ledger, "2025-12-31", chart["mortgage"], "20000.00", chart["bank"])
    post_entry(ledger, "2026-02-01", chart["mortgage"], "640.00", chart["bank"])  # after the start date
    r = api.post("/loans", json=loan_body(
        chart, start_date="2026-01-15", opening_balance="172345.67", advance_date="2020-06-01",
        original_principal="200000.00", adjustment_account_id=chart["equity"],
    ))
    assert r.status_code == 201, r.text
    [opening] = r.json()["reconciliations"]
    assert opening["adjustment_amount"] == "-7654.33"
    assert opening["adjustment_account_id"] == chart["equity"]
    entry = api.get(f"/journal-entries/{opening['adjustment_entry_id']}").json()
    assert entry["entry_date"] == "2026-01-15"
    assert sorted((line["account_id"], line["amount"]) for line in entry["lines"]) == sorted([
        (chart["mortgage"], "7654.33"), (chart["equity"], "-7654.33"),
    ])
    assert r.json()["current_balance"] == "171705.67"


def test_an_overlapping_loan_on_the_same_liability_account_is_refused(api, chart, ledger) -> None:
    post_entry(ledger, "2026-01-15", chart["trust"], "100000.00", chart["mortgage"])
    assert api.post("/loans", json=loan_body(chart)).status_code == 201
    r = api.post("/loans", json=loan_body(
        chart, name="Second", start_date="2030-01-15", maturity_date="2035-01-15",
        first_payment_date="2030-02-15", adjustment_account_id=chart["equity"],
    ))
    assert r.status_code == 409, r.text
    assert "Mortgage - 12 Elm St" in r.text and "Elm St mortgage" in r.text


def test_a_renewal_on_the_same_account_may_start_on_the_maturity_date(api, chart, ledger) -> None:
    post_entry(ledger, "2026-01-15", chart["trust"], "100000.00", chart["mortgage"])
    assert api.post("/loans", json=loan_body(chart)).status_code == 201
    r = api.post("/loans", json=loan_body(
        chart, name="Renewal", start_date="2031-01-15", maturity_date="2036-01-15",
        first_payment_date="2031-02-15", opening_balance="100000.00", amortization_months=240,
    ))
    assert r.status_code == 201, r.text


@pytest.mark.parametrize("role, other_type", [("liability_account_id", "asset"), ("interest_account_id", "liability")])
def test_wrong_account_types_are_refused(api, chart, ledger, role, other_type) -> None:
    wrong = ledger.create_account(AccountCreate(name="Wrong one", type=other_type)).id
    r = api.post("/loans", json=loan_body(chart, **{role: wrong}))
    assert r.status_code == 422, r.text
    assert "Wrong one" in r.text and other_type in r.text


def test_unknown_lender_is_refused(api, chart) -> None:
    r = api.post("/loans", json=loan_body(chart, lender_party_id=999))
    assert r.status_code == 422 and "999" in r.text


# --- list and read -------------------------------------------------------------------------


def test_list_filters_by_status_and_get_returns_the_terms(api, chart, ledger) -> None:
    post_entry(ledger, "2026-01-15", chart["trust"], "100000.00", chart["mortgage"])
    active = api.post("/loans", json=loan_body(chart)).json()
    post_entry(ledger, "2019-03-01", chart["trust"], "50000.00", chart["mortgage2"])
    matured = api.post("/loans", json=loan_body(
        chart, name="Oak Ave mortgage", liability_account_id=chart["mortgage2"], start_date="2019-03-01",
        maturity_date="2024-03-01", first_payment_date="2019-04-01", opening_balance="50000.00",
        payment_frequency="semi_monthly", second_payment_day=15,
    )).json()

    everything = api.get("/loans").json()["loans"]
    assert [(x["name"], x["status"]) for x in everything] == [
        ("Elm St mortgage", "active"), ("Oak Ave mortgage", "matured"),
    ]
    assert [x["id"] for x in api.get("/loans", params={"status": "active"}).json()["loans"]] == [active["id"]]
    assert [x["id"] for x in api.get("/loans", params={"status": "matured"}).json()["loans"]] == [matured["id"]]
    assert api.get("/loans", params={"status": "paid_out"}).json()["loans"] == []
    assert api.get("/loans", params={"status": "bogus"}).status_code == 422

    loan = api.get(f"/loans/{matured['id']}").json()
    assert (loan["payment_frequency"], loan["second_payment_day"], loan["maturity_date"]) == (
        "semi_monthly", 15, "2024-03-01",
    )
    assert (loan["compounding"], loan["rate_change_policy"], loan["grace_days"]) == ("semi_annual", "held", 5)
    assert api.get("/loans/999").status_code == 404


# --- permissions ---------------------------------------------------------------------------


def test_viewer_reads_loans_but_cannot_create_or_preview(client_with_permissions, chart, ledger) -> None:
    c = client_with_permissions("loans:read")
    assert c.get("/loans").status_code == 200
    r = c.post("/loans", json=loan_body(chart))
    assert (r.status_code, r.json()) == (403, {"detail": "Missing permission loans:manage."})
    r = c.post("/loans/preview", json=terms())
    assert (r.status_code, r.json()) == (403, {"detail": "Missing permission loans:manage."})
    r = client_with_permissions().get("/loans/1")
    assert (r.status_code, r.json()) == (403, {"detail": "Missing permission loans:read."})
