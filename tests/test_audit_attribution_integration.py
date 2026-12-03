"""Audit attribution (#335): who created and last updated each audited record, through HTTP."""

from __future__ import annotations

from contextlib import contextmanager

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from psycopg import connect
from psycopg.rows import dict_row

from tallybadger.api.routes import ledger as ledger_routes
from tallybadger.audit import Actor
from tallybadger.auth.access import request_actor
from tallybadger.auth.service import AuthService
from tallybadger.ledger.models import AccountCreate
from tallybadger.ledger.service import LedgerService
from tallybadger.main import app
from conftest import KEY_TESTER

pytestmark = pytest.mark.integration

AUDIT = ("created_by", "created_via", "created_at", "updated_by", "updated_via", "updated_at")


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


def by(record: dict) -> tuple:
    return record["created_by"], record["created_via"], record["updated_by"], record["updated_via"]


def unique(name: str) -> str:
    import uuid

    return f"{name} {uuid.uuid4().hex[:8]}"


def test_session_create_stamps_username_and_no_key(http_client: TestClient, ledger) -> None:
    r = http_client.post("/accounts", json={"name": unique("Audit Cash"), "type": "asset"})
    assert r.status_code == 201, r.text
    account = r.json()
    assert set(AUDIT) <= set(account)
    assert by(account) == ("tester", None, "tester", None)
    assert account["created_at"] is not None and account["updated_at"] is not None


def test_api_key_update_stamps_username_and_key_name(client_with_api_key, ledger) -> None:
    account = ledger.create_account(AccountCreate(name=unique("Audit Bank"), type="asset"))
    client = client_with_api_key(["accounts:update", "accounts:read"], ["accounts:update", "accounts:read"])
    r = client.patch(f"/accounts/{account.id}", json={"name": unique("Audit Bank renamed")})
    assert r.status_code == 200, r.text
    assert by(r.json()) == ("system", None, KEY_TESTER, "test key")
    listed = next(a for a in client.get("/accounts").json() if a["id"] == account.id)
    assert by(listed) == ("system", None, KEY_TESTER, "test key")


def test_backend_changes_are_attributed_to_system(ledger) -> None:
    account = ledger.create_account(AccountCreate(name=unique("Backend"), type="asset"))
    assert (account.created_by, account.created_via, account.updated_by) == ("system", None, "system")


def test_pre_existing_rows_read_as_system(integration_db_url: str) -> None:
    with connect(integration_db_url, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT created_by, created_via, updated_by, updated_via FROM users WHERE username = 'system'"
        ).fetchone()
    assert row == {"created_by": "system", "created_via": None, "updated_by": "system", "updated_via": None}


def _accounts(client: TestClient) -> tuple[int, int]:
    cash = client.post("/accounts", json={"name": unique("Cash"), "type": "asset"}).json()["id"]
    rent = client.post("/accounts", json={"name": unique("Rent"), "type": "expense"}).json()["id"]
    return cash, rent


def test_session_attribution_on_ledger_records(http_client: TestClient, ledger) -> None:
    cash, rent = _accounts(http_client)
    party = http_client.post("/parties", json={"name": unique("Landlord")})
    assert party.status_code == 201, party.text
    assert by(party.json()) == ("tester", None, "tester", None)

    entry = http_client.post("/journal-entries", json={
        "entry_date": "2026-05-01", "summary": "Rent",
        "lines": [{"account_id": rent, "amount": "10"}, {"account_id": cash, "amount": "-10"}],
    })
    assert entry.status_code == 201, entry.text
    entry_id = entry.json()["id"]
    assert by(entry.json()) == ("tester", None, "tester", None)
    detail = http_client.get(f"/journal-entries/{entry_id}").json()
    assert by(detail) == ("tester", None, "tester", None)
    listed = http_client.get("/journal-entries").json()
    rows = listed["items"] if isinstance(listed, dict) else listed
    assert by(next(e for e in rows if e["id"] == entry_id)) == ("tester", None, "tester", None)

    pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
    att = http_client.post(f"/journal-entries/{entry_id}/attachments",
                           files={"file": ("bill.pdf", pdf, "application/pdf")}, data={"summary": "bill"})
    assert att.status_code == 201, att.text
    assert by(att.json()) == ("tester", None, "tester", None)

    cheque = http_client.post("/cheques", json={
        "credit_account_id": cash, "debit_account_id": rent, "summary": "Cheque",
        "cheque_number": 9000 + entry_id % 1000, "issue_date": "2026-05-10", "amount": "10.00",
    })
    assert cheque.status_code == 201, cheque.text
    assert by(cheque.json()) == ("tester", None, "tester", None)

    settings = http_client.patch("/ledger-settings", json={})
    assert settings.status_code == 200, settings.text
    assert set(AUDIT) <= set(settings.json())


def test_session_attribution_on_configuration_records(http_client: TestClient, ledger) -> None:
    rule_set = http_client.post("/import-rules/cel/rule-sets", json={
        "name": unique("rules"),
        "rule_set": {"rules": [{"sort_order": 10, "enabled": True,
                                "expression": '{"set": {"tag": "a"}}', "captures": []}]},
    })
    assert rule_set.status_code == 201, rule_set.text
    assert by(rule_set.json()) == ("tester", None, "tester", None)

    template = http_client.post("/import-templates", json={
        "name": unique("template"), "has_header_row": True,
        "columns": [{"attribute_name": "posted_on", "data_type": "date", "date_format": "YYYY-MM-DD"},
                    {"attribute_name": "amount", "data_type": "numeric"}],
    })
    assert template.status_code == 201, template.text
    assert by(template.json()) == ("tester", None, "tester", None)

    preset = http_client.post("/journal-entry-filter-presets", json={"name": unique("preset"), "definition": {}})
    assert preset.status_code == 201, preset.text
    assert by(preset.json()) == ("tester", None, "tester", None)


def test_security_records_are_attributed(api_key_auth: AuthService, client_with_api_key) -> None:
    client = client_with_api_key(
        ["security-settings:update", "security-settings:read", "users:manage", "roles:manage"],
        ["security-settings:update", "security-settings:read", "users:manage", "roles:manage"],
    )
    before = client.get("/security-settings").json()
    r = client.patch("/security-settings", json={"password_history": before["password_history"]})
    assert r.status_code == 200, r.text
    assert (r.json()["updated_by"], r.json()["updated_via"]) == (KEY_TESTER, "test key")
    assert client.get("/security-settings").json()["updated_via"] == "test key"

    role = client.post("/roles", json={"name": unique("Clerk"), "permissions": ["accounts:read"]})
    assert role.status_code == 201, role.text
    assert by(role.json()) == (KEY_TESTER, "test key", KEY_TESTER, "test key")

    user = client.post("/users", json={"username": "audited", "password": "correct horse battery staple",
                                       "role_id": role.json()["id"]})
    assert user.status_code == 201, user.text
    assert by(user.json()) == (KEY_TESTER, "test key", KEY_TESTER, "test key")



def test_api_key_created_through_a_session_is_attributed(api_key_auth: AuthService) -> None:
    admin = next(r["id"] for r in api_key_auth.list_roles() if r["name"] == "Administrator")
    api_key_auth.create_user("alice", "correct horse battery staple", role_id=admin)
    with TestClient(app, base_url="https://testserver", headers={"Origin": "https://testserver"}) as c:
        assert c.post("/auth/login", json={"username": "alice",
                                           "password": "correct horse battery staple"}).status_code == 200
        r = c.post("/api-keys", json={"name": "phone", "permissions": ["accounts:read"]})
        assert r.status_code == 201, r.text
        assert by(r.json()) == ("alice", None, "alice", None)
        listed = c.get("/api-keys").json()
    assert by(next(k for k in listed if k["name"] == "phone")) == ("alice", None, "alice", None)
