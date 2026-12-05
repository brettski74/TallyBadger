"""Capture upload (#364): a phone Capture posts a Bill on the Instance, through HTTP."""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from psycopg import connect
from psycopg.rows import dict_row

from tallybadger.api.routes import ledger as ledger_routes
from tallybadger.audit import Actor
from tallybadger.auth.access import request_actor
from tallybadger.auth.permissions import ALL_PERMISSIONS
from tallybadger.auth.service import AuthService, SignedInUser
from tallybadger.ledger.models import AccountCreate, LedgerSettingsUpdate, PartyCreate, PartyUpdate
from tallybadger.ledger.service import LedgerService
from tallybadger.main import app
from conftest import KEY_TESTER

pytestmark = pytest.mark.integration

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
PHONE = ["captures:create", "accounts:read", "parties:read"]
FULL_ROLE = [
    "captures:create", "captures:read", "accounts:read", "parties:read",
    "journal-entries:read", "accrual-plans:read", "obligations:read", "attachments:read",
    "ledger-settings:read",
]


@pytest.fixture(scope="session", autouse=True)
def migrated_database(integration_db_url: str) -> None:
    from tallybadger.db_migrations import apply_sql_migrations

    apply_sql_migrations(integration_db_url)


@pytest.fixture(autouse=True)
def clean_database(integration_db_url: str):
    with connect(integration_db_url) as conn:
        with conn.transaction():
            conn.execute(
                """
                TRUNCATE TABLE captures, settlement_allocations, accrual_obligations,
                  journal_entry_attachments, attachments, journal_lines, journal_entries,
                  import_batches, accrual_plans, cheques, party_match_patterns, parties,
                  accounts, cel_rule_sets, import_templates
                RESTART IDENTITY CASCADE
                """
            )
            conn.execute("INSERT INTO ledger_settings (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
            conn.execute("UPDATE ledger_settings SET max_attachment_upload_bytes = 5242880")
    yield


@pytest.fixture
def ledger(integration_db_url: str):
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
    ap = ledger.create_account(AccountCreate(name="Accounts Payable", type="liability"))
    utilities = ledger.create_account(AccountCreate(name="Utilities", type="expense"))
    cash = ledger.create_account(AccountCreate(name="Petty Cash", type="asset"))
    party = ledger.create_party(PartyCreate(name="Acme Plumbing", role="vendor", is_active=True))
    ledger.update_ledger_settings(LedgerSettingsUpdate(accounts_payable_account_id=ap.id))
    return {"expense": utilities.id, "cash": cash.id, "party": party.id}


def details(chart: dict[str, int], **overrides) -> dict:
    base = {
        "client_id": str(uuid.uuid4()),
        "party_id": chart["party"],
        "expense_account_id": chart["expense"],
        "amount": "125.50",
        "bill_date": "2026-05-30",
        "due_date": "2026-06-15",
        "summary": "Invoice May",
        "external_reference": "INV-77",
        "payment_kind": "unpaid",
        "captured_at": "2026-05-30T10:15:00+10:00",
    }
    base.update(overrides)
    return base


def upload(client: TestClient, body: dict, pdf: bytes = PDF, name: str = "scan.pdf", mime: str = "application/pdf"):
    return client.post(
        "/captures",
        files={"file": (name, pdf, mime)},
        data={"details": json.dumps(body)},
    )


def plans_of(client: TestClient) -> list[dict]:
    return client.get("/accrual-plans").json()["plans"]


READS = ["journal-entries:read", "accrual-plans:read", "obligations:read", "attachments:read"]


def phone(client_with_api_key):
    """A phone's key, plus the read Permissions the tests assert through."""
    return client_with_api_key(PHONE + READS, FULL_ROLE)


def test_unpaid_capture_posts_the_scan_a_bill_result(client_with_api_key, chart, ledger) -> None:
    c = phone(client_with_api_key)
    r = upload(c, details(chart))
    assert r.status_code == 201, r.text
    capture = r.json()
    assert capture["status"] == "posted" and capture["review_reasons"] == []

    plans = plans_of(c)
    assert [p["name"] for p in plans] == ["20260530 Acme Plumbing Invoice May"]
    assert plans[0]["frequency"] == "monthly_day" and plans[0]["direction"] == "expense"
    assert plans[0]["start_date"] == plans[0]["end_date"] == "2026-05-30"

    obligations = c.get(f"/obligations/{chart['party']}").json()
    assert len(obligations) == 1
    assert Decimal(obligations[0]["open_amount"]) == Decimal("125.50")
    assert obligations[0]["status"] == "open" and obligations[0]["due_date"] == "2026-06-15"

    entry_id = obligations[0]["source_entry_id"]
    entry = c.get(f"/journal-entries/{entry_id}").json()
    assert entry["entry_date"] == "2026-05-30"
    attachments = c.get(f"/journal-entries/{entry_id}/attachments").json()
    assert len(attachments) == 1
    assert attachments[0]["original_filename"] == "20260530.acme-plumbing.invoice-may.pdf"
    assert attachments[0]["mime_type"] == "application/pdf"
    assert attachments[0]["summary"] == "Invoice May"
    assert attachments[0]["external_reference"] == "INV-77"


def test_card_or_transfer_leaves_the_obligation_open(client_with_api_key, chart) -> None:
    c = phone(client_with_api_key)
    r = upload(c, details(chart, payment_kind="card_or_transfer"))
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "posted"
    obligations = c.get(f"/obligations/{chart['party']}").json()
    assert [o["status"] for o in obligations] == ["open"]


def test_cash_capture_settles_from_the_chosen_cash_account(client_with_api_key, chart) -> None:
    c = phone(client_with_api_key)
    r = upload(c, details(chart, payment_kind="cash", cash_account_id=chart["cash"]))
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "posted"
    assert c.get(f"/obligations/{chart['party']}").json() == []
    rows = c.get(f"/accounts/{chart['cash']}/lines").json()
    assert [Decimal(str(x["amount"])) for x in rows] == [Decimal("-125.50")]
    assert rows[0]["entry_date"] == "2026-05-30"


def test_cash_capture_needs_a_valid_cash_account(client_with_api_key, chart) -> None:
    c = phone(client_with_api_key)
    missing = upload(c, details(chart, payment_kind="cash"))
    assert missing.status_code == 422 and "cash account" in missing.json()["detail"]
    wrong = upload(c, details(chart, payment_kind="cash", cash_account_id=chart["expense"]))
    assert wrong.status_code == 422 and "Utilities" in wrong.json()["detail"]
    assert plans_of(c) == []


def test_repeating_a_client_id_returns_the_same_capture_and_no_second_bill(client_with_api_key, chart) -> None:
    c = phone(client_with_api_key)
    body = details(chart)
    first = upload(c, body)
    again = upload(c, body)
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["id"] == first.json()["id"] and again.json()["status"] == "posted"
    assert len(plans_of(c)) == 1
    assert len(c.get(f"/obligations/{chart['party']}").json()) == 1


def test_posts_are_attributed_to_the_keys_user_and_key_name(client_with_api_key, chart) -> None:
    c = phone(client_with_api_key)
    r = upload(c, details(chart))
    assert r.status_code == 201, r.text
    assert (r.json()["created_by"], r.json()["created_via"]) == (KEY_TESTER, "test key")
    assert (r.json()["uploaded_by"], r.json()["uploaded_via"]) == (KEY_TESTER, "test key")
    plan = plans_of(c)[0]
    assert (plan["created_by"], plan["created_via"]) == (KEY_TESTER, "test key")
    obligation = c.get(f"/obligations/{chart['party']}").json()[0]
    assert (obligation["created_by"], obligation["created_via"]) == (KEY_TESTER, "test key")
    entry = c.get(f"/journal-entries/{obligation['source_entry_id']}").json()
    assert (entry["created_by"], entry["created_via"]) == (KEY_TESTER, "test key")
    attachment = c.get(f"/journal-entries/{obligation['source_entry_id']}/attachments").json()[0]
    assert (attachment["created_by"], attachment["created_via"]) == (KEY_TESTER, "test key")


def test_the_posted_capture_keeps_its_record_but_drops_its_document(client_with_api_key, chart, integration_db_url) -> None:
    c = phone(client_with_api_key)
    body = details(chart)
    assert upload(c, body).status_code == 201
    with connect(integration_db_url, row_factory=dict_row) as conn:
        row = conn.execute("SELECT status, document, summary FROM captures").fetchone()
    assert row["status"] == "posted" and row["document"] is None and row["summary"] == "Invoice May"


def test_non_pdf_and_oversized_uploads_are_rejected(client_with_api_key, chart, ledger) -> None:
    c = phone(client_with_api_key)
    jpeg = b"\xff\xd8\xff\xe0" + b"0" * 64
    r = upload(c, details(chart), pdf=jpeg, name="scan.pdf", mime="application/pdf")
    assert r.status_code == 415, r.text
    r = upload(c, details(chart), pdf=b"just text", name="scan.pdf")
    assert r.status_code == 415
    ledger.update_ledger_settings(LedgerSettingsUpdate(max_attachment_upload_bytes=100))
    r = upload(c, details(chart), pdf=PDF + b"0" * 200)
    assert r.status_code == 413, r.text
    assert plans_of(c) == []


def test_invalid_details_are_rejected_without_storing_anything(client_with_api_key, chart, integration_db_url) -> None:
    c = phone(client_with_api_key)
    cases = [
        details(chart, party_id=None, party_name="Brand New Contractor"),
        details(chart, party_id=99999),
        details(chart, expense_account_id=99999),
        details(chart, amount="0"),
        details(chart, payment_kind="barter"),
    ]
    for body in cases:
        assert upload(c, body).status_code == 422, body
    assert upload(c, {"client_id": "not-a-uuid"}).status_code == 422
    assert c.post("/captures", files={"file": ("s.pdf", PDF, "application/pdf")}).status_code == 422
    with connect(integration_db_url) as conn:
        assert conn.execute("SELECT COUNT(*) FROM captures").fetchone()[0] == 0


def test_inactive_party_is_rejected_with_its_name(client_with_api_key, chart, ledger) -> None:
    ledger.update_party(chart["party"], PartyUpdate(is_active=False))
    r = upload(phone(client_with_api_key), details(chart))
    assert r.status_code == 422 and "Acme Plumbing" in r.json()["detail"]


def test_status_lists_only_the_callers_own_uploads(client_with_api_key, chart, api_key_auth: AuthService, new_client) -> None:
    c = phone(client_with_api_key)
    mine = details(chart)
    assert upload(c, mine).status_code == 201
    unknown = str(uuid.uuid4())

    r = c.get("/captures/status", params={"client_ids": f"{mine['client_id']},{unknown}"})
    assert r.status_code == 200, r.text
    assert [(s["client_id"], s["status"]) for s in r.json()] == [(mine["client_id"], "posted")]
    r = c.get("/captures/status", params=[("client_ids", mine["client_id"]), ("client_ids", unknown)])
    assert [s["client_id"] for s in r.json()] == [mine["client_id"]]

    role = api_key_auth.create_role("Other phone", FULL_ROLE)
    api_key_auth.create_user("otheruser", "correct horse battery staple", role_id=role["id"])
    owner = SignedInUser(api_key_auth.get_user_id("otheruser"), "otheruser", False, permissions=frozenset(ALL_PERMISSIONS))
    secret = api_key_auth.create_api_key(owner, "other", PHONE)["secret"]
    other = new_client(headers={"Authorization": f"Bearer {secret}"})
    assert other.get("/captures/status", params={"client_ids": mine["client_id"]}).json() == []
    # And resending the same client_id from another User's key reveals nothing.
    assert upload(other, mine).status_code == 409


def test_upload_limit_is_readable_with_accounts_read(client_with_api_key, chart) -> None:
    c = client_with_api_key(["accounts:read"], ["accounts:read"])
    r = c.get("/ledger-settings")
    assert r.status_code == 200, r.text
    assert r.json()["max_attachment_upload_bytes"] == 5242880


def test_routes_enforce_their_permissions_for_a_key_limited_by_its_role(client_with_api_key, chart) -> None:
    key_only = client_with_api_key(PHONE, ["accounts:read"])
    r = upload(key_only, details(chart))
    assert r.status_code == 403 and r.json()["detail"] == "Missing permission captures:create."
    r = key_only.get("/captures/status", params={"client_ids": str(uuid.uuid4())})
    assert r.status_code == 403 and r.json()["detail"] == "Missing permission captures:create."


def test_routes_refuse_a_key_without_captures_create(client_with_api_key, chart) -> None:
    c = client_with_api_key(["accounts:read"], FULL_ROLE)
    assert upload(c, details(chart)).json()["detail"] == "Missing permission captures:create."
    r = c.get("/captures/status", params={"client_ids": str(uuid.uuid4())})
    assert r.json()["detail"] == "Missing permission captures:create."


def test_phone_posted_bill_is_settled_by_csv_with_the_attachment_carried_forward(client_with_api_key, chart, ledger) -> None:
    c = client_with_api_key(
        PHONE + ["imports:execute", "cel-rule-sets:create", "journal-entries:read", "accrual-plans:read",
                 "obligations:read", "attachments:read"],
        FULL_ROLE + ["imports:execute", "cel-rule-sets:create"],
    )
    assert upload(c, details(chart, payment_kind="card_or_transfer")).status_code == 201
    expression = (
        '{"set": {"settlement": "payment", "summary": attributes["summary"], '
        '"amount": attributes["amount"], "date": attributes["date"], '
        '"dr-account": "Utilities", "dr-party": "Acme Plumbing", "cr-account": "Petty Cash"}}'
    )
    rs = c.post(
        "/import-rules/cel/rule-sets",
        json={"name": "pay vendor", "rule_set": {"rules": [{"sort_order": 10, "expression": expression}]}},
    )
    assert rs.status_code == 201, rs.text
    r = c.post(
        "/imports/csv/execute",
        json={
            "csv_text": "date,summary,amount\n2026-06-10,Pay Acme,125.50\n",
            "basename": "bank.csv",
            "has_header_row": True,
            "columns": [
                {"attribute_name": "date", "data_type": "date", "date_format": "YYYY-MM-DD"},
                {"attribute_name": "summary", "data_type": "string"},
                {"attribute_name": "amount", "data_type": "numeric"},
            ],
            "cel_rule_set_id": rs.json()["id"],
        },
    )
    assert r.status_code == 200, r.text
    assert c.get(f"/obligations/{chart['party']}").json() == []
    settled_entry = r.json()["entries"][0]["id"] if "id" in r.json()["entries"][0] else r.json()["entries"][0]["entry_id"]
    attachments = c.get(f"/journal-entries/{settled_entry}/attachments").json()
    assert [a["original_filename"] for a in attachments] == ["20260530.acme-plumbing.invoice-may.pdf"]


def test_built_in_roles_grant_the_capture_permissions(api_key_auth: AuthService) -> None:
    roles = {r["name"]: set(r["permissions"]) for r in api_key_auth.list_roles()}
    captures = {"captures:create", "captures:read", "captures:review"}
    assert captures <= roles["Administrator"] and captures <= roles["Bookkeeper"]
    assert roles["Viewer"] & captures == {"captures:read"}
    assert roles["System"] & captures == set()
