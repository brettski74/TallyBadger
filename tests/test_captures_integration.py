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
from tallybadger.ledger.models import (
    AccountCreate, AccountUpdate, JournalEntryWrite, JournalLineIn, LedgerSettingsUpdate, PartyCreate,
    PartyUpdate,
)
from tallybadger.ledger.service import LedgerService
from tallybadger.main import app
from conftest import KEY_TESTER

pytestmark = pytest.mark.integration

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
PHONE = ["captures:create", "accounts:read", "parties:read"]
FULL_ROLE = [
    "captures:create", "captures:read", "accounts:read", "parties:read",
    "journal-entries:read", "accrual-plans:read", "obligations:read", "attachments:read",
    "ledger-settings:read", "accrual-plans:create", "attachments:create",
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


# --- Capture review rules (#365) ---


def codes(capture: dict) -> list[str]:
    return sorted(r["code"] for r in capture["review_reasons"])


def assert_in_review(client: TestClient, response, *expected: str) -> dict:
    """The upload answered 201 pending_review with exactly ``expected`` reasons, and posted nothing."""
    assert response.status_code == 201, response.text
    capture = response.json()
    assert capture["status"] == "pending_review"
    assert codes(capture) == sorted(expected)
    assert all(r["message"] for r in capture["review_reasons"])
    assert capture["has_document"] is True
    assert capture["journal_entry_id"] is None
    assert plans_of(client) == []
    return capture


def test_free_text_party_goes_to_review_and_creates_no_party(client_with_api_key, chart) -> None:
    c = phone(client_with_api_key)
    body = details(chart, party_id=None, party_name="Bob the Builder")
    capture = assert_in_review(c, upload(c, body), "unknown_party")
    assert capture["party_name"] == "Bob the Builder" and capture["party_id"] is None
    assert [p["name"] for p in c.get("/parties").json()] == ["Acme Plumbing"]


def test_party_id_that_does_not_exist_goes_to_review(client_with_api_key, chart) -> None:
    c = phone(client_with_api_key)
    assert_in_review(c, upload(c, details(chart, party_id=9999)), "unknown_party")


def test_inactive_party_goes_to_review(client_with_api_key, chart, ledger) -> None:
    ledger.update_party(chart["party"], PartyUpdate(is_active=False))
    c = phone(client_with_api_key)
    capture = assert_in_review(c, upload(c, details(chart)), "inactive_party")
    assert "Acme Plumbing" in capture["review_reasons"][0]["message"]


def test_inactive_expense_account_goes_to_review(client_with_api_key, chart, ledger) -> None:
    ledger.update_account(chart["expense"], AccountUpdate(is_active=False))
    c = phone(client_with_api_key)
    capture = assert_in_review(c, upload(c, details(chart)), "inactive_account")
    assert "Utilities" in capture["review_reasons"][0]["message"]


def test_inactive_cash_account_goes_to_review(client_with_api_key, chart, ledger) -> None:
    ledger.update_account(chart["cash"], AccountUpdate(is_active=False))
    c = phone(client_with_api_key)
    body = details(chart, payment_kind="cash", cash_account_id=chart["cash"])
    assert_in_review(c, upload(c, body), "inactive_account")


def test_cash_payment_with_missing_or_wrong_cash_account_goes_to_review(client_with_api_key, chart) -> None:
    c = phone(client_with_api_key)
    missing = assert_in_review(c, upload(c, details(chart, payment_kind="cash")), "invalid_cash_account")
    assert "cash account" in missing["review_reasons"][0]["message"]
    wrong = upload(c, details(chart, payment_kind="cash", cash_account_id=chart["expense"]))
    assert_in_review(c, wrong, "invalid_cash_account")
    absent = upload(c, details(chart, payment_kind="cash", cash_account_id=9999))
    assert_in_review(c, absent, "invalid_cash_account")


def test_unpaid_capture_ignores_a_stray_cash_account(client_with_api_key, chart) -> None:
    c = phone(client_with_api_key)
    r = upload(c, details(chart, payment_kind="unpaid", cash_account_id=chart["expense"]))
    assert r.status_code == 201 and r.json()["status"] == "posted"


def test_an_expense_account_that_is_not_an_expense_ends_in_review(client_with_api_key, chart) -> None:
    c = phone(client_with_api_key)
    assert_in_review(c, upload(c, details(chart, expense_account_id=chart["cash"])), "post_failed")


def test_an_unknown_expense_account_is_rejected_and_stores_nothing(client_with_api_key, chart) -> None:
    c = phone(client_with_api_key)
    r = upload(c, details(chart, expense_account_id=9999))
    assert r.status_code == 422 and "expense account 9999" in r.json()["detail"]
    assert plans_of(c) == []


def test_a_role_that_cannot_create_bills_sends_the_capture_to_review(client_with_api_key, chart) -> None:
    role = [p for p in FULL_ROLE if p not in ("accrual-plans:create", "attachments:create")]
    c = client_with_api_key(PHONE + READS, role)
    assert_in_review(c, upload(c, details(chart)), "not_permitted")


def test_a_role_that_cannot_attach_names_the_missing_permission(client_with_api_key, chart) -> None:
    c = client_with_api_key(PHONE + READS, [p for p in FULL_ROLE if p != "attachments:create"])
    capture = assert_in_review(c, upload(c, details(chart)), "not_permitted")
    assert "attachments:create" in capture["review_reasons"][0]["message"]


def test_the_keys_own_permissions_do_not_count_for_not_permitted(client_with_api_key, chart) -> None:
    # The key lists only the phone preset, but its User's Role can create Bills: it still posts.
    c = client_with_api_key(PHONE + READS, FULL_ROLE)
    assert upload(c, details(chart)).json()["status"] == "posted"


def test_several_reasons_are_all_listed(client_with_api_key, chart, ledger) -> None:
    ledger.update_account(chart["expense"], AccountUpdate(is_active=False))
    c = client_with_api_key(PHONE + READS, [p for p in FULL_ROLE if p != "accrual-plans:create"])
    body = details(chart, party_id=None, party_name="Nobody", payment_kind="cash")
    assert_in_review(c, upload(c, body), "unknown_party", "inactive_account", "invalid_cash_account", "not_permitted")


def test_a_clean_capture_still_posts_automatically(client_with_api_key, chart) -> None:
    c = phone(client_with_api_key)
    r = upload(c, details(chart, payment_kind="cash", cash_account_id=chart["cash"]))
    assert r.status_code == 201 and r.json()["status"] == "posted" and r.json()["review_reasons"] == []


def test_repeating_a_pending_review_client_id_returns_its_status_and_reasons_unchanged(
    client_with_api_key, chart, ledger,
) -> None:
    c = phone(client_with_api_key)
    body = details(chart, party_id=None, party_name="Bob")
    first = upload(c, body)
    ledger.create_party(PartyCreate(name="Bob", role="vendor", is_active=True))
    again = upload(c, body)
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["status"] == "pending_review"
    assert again.json()["review_reasons"] == first.json()["review_reasons"]
    statuses = c.get("/captures/status", params={"client_ids": body["client_id"]}).json()
    assert statuses == [{
        "client_id": body["client_id"], "status": "pending_review",
        "review_reasons": first.json()["review_reasons"],
    }]
    assert plans_of(c) == []


def post_prior_bill(c: TestClient, chart, **overrides) -> dict:
    r = upload(c, details(chart, **overrides))
    assert r.status_code == 201 and r.json()["status"] == "posted", r.text
    return r.json()


def test_same_amount_open_bill_within_14_days_is_a_possible_duplicate(client_with_api_key, chart) -> None:
    c = phone(client_with_api_key)
    prior = post_prior_bill(c, chart, bill_date="2026-05-30")
    obligation = c.get(f"/obligations/{chart['party']}").json()[0]

    second = upload(c, details(chart, bill_date="2026-06-13"))
    assert second.status_code == 201 and second.json()["status"] == "pending_review"
    assert codes(second.json()) == ["possible_duplicate"]
    (match,) = second.json()["review_reasons"][0]["matches"]
    assert match["journal_entry_id"] == prior["journal_entry_id"] == obligation["source_entry_id"]
    assert match["obligation_id"] == obligation["id"]
    assert match["entry_date"] == "2026-05-30" and Decimal(match["amount"]) == Decimal("125.50")
    assert len(plans_of(c)) == 1


def test_duplicate_window_is_14_days_either_side(client_with_api_key, chart) -> None:
    c = phone(client_with_api_key)
    post_prior_bill(c, chart, bill_date="2026-05-30")
    assert upload(c, details(chart, bill_date="2026-06-14")).json()["status"] == "posted"  # 15 days after 05-30
    # Now on file: 05-30 and 06-14. 05-16 is 14 days before 05-30 (inside) and 29 before 06-14.
    inside = upload(c, details(chart, bill_date="2026-05-16")).json()
    assert [m["entry_date"] for m in inside["review_reasons"][0]["matches"]] == ["2026-05-30"]
    # 05-15 is 15 days before 05-30 and 30 before 06-14: outside both.
    assert upload(c, details(chart, bill_date="2026-05-15")).json()["status"] == "posted"


def test_a_different_amount_or_party_is_not_a_duplicate(client_with_api_key, chart, ledger) -> None:
    c = phone(client_with_api_key)
    post_prior_bill(c, chart)
    assert upload(c, details(chart, amount="125.51")).json()["status"] == "posted"
    other = ledger.create_party(PartyCreate(name="Other Co", role="vendor", is_active=True))
    assert upload(c, details(chart, party_id=other.id)).json()["status"] == "posted"


def test_a_journal_entry_line_of_the_same_absolute_amount_is_a_possible_duplicate(
    client_with_api_key, chart, ledger,
) -> None:
    bank = ledger.create_account(AccountCreate(name="Bank", type="asset"))
    entry = ledger.create_entry(JournalEntryWrite(
        entry_date=date(2026, 5, 25), summary="Card payment Acme",
        lines=[
            JournalLineIn(account_id=chart["expense"], party_id=chart["party"], amount=Decimal("125.50")),
            JournalLineIn(account_id=bank.id, amount=Decimal("-125.50")),
        ],
    ))
    c = phone(client_with_api_key)
    capture = upload(c, details(chart, bill_date="2026-05-30")).json()
    assert capture["status"] == "pending_review" and codes(capture) == ["possible_duplicate"]
    (match,) = capture["review_reasons"][0]["matches"]
    assert match["journal_entry_id"] == entry.id and match["obligation_id"] is None
    assert plans_of(c) == []


def test_a_settled_bill_is_still_found_through_its_journal_entry(client_with_api_key, chart) -> None:
    c = phone(client_with_api_key)
    post_prior_bill(c, chart, payment_kind="cash", cash_account_id=chart["cash"])
    assert codes(upload(c, details(chart)).json()) == ["possible_duplicate"]


def test_an_unexpected_posting_error_ends_in_review_as_post_failed(
    client_with_api_key, chart, integration_db_url,
) -> None:
    with connect(integration_db_url) as conn:
        conn.execute("UPDATE ledger_settings SET accounts_payable_account_id = NULL")
    c = phone(client_with_api_key)
    r = upload(c, details(chart))
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "pending_review" and codes(r.json()) == ["post_failed"]
    assert r.json()["review_reasons"][0]["message"]
    assert r.json()["has_document"] is True
    again = upload(c, {**details(chart), "client_id": r.json()["client_id"]})
    assert again.status_code == 200 and again.json()["id"] == r.json()["id"]
    assert plans_of(c) == []
