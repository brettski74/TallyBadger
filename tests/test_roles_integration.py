"""Roles and Permissions (#331): built-in and custom Roles, Role assignment and enforcement over HTTP."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from psycopg import connect

from tallybadger.auth.api_keys import new_secret
from tallybadger.auth.service import AuthService, get_auth_service
from tallybadger.db import connect_database
from tallybadger.main import app

pytestmark = pytest.mark.integration

ORIGIN = {"Origin": "https://testserver"}
PASSWORD = "correct horse battery"

READS = [
    "accounts:read", "parties:read", "journal-entries:read", "attachments:read", "accrual-plans:read",
    "obligations:read", "cheques:read", "import-batches:read", "import-templates:read",
    "cel-rule-sets:read", "filter-presets:read", "ledger-settings:read", "reports:read",
    "captures:read", "loans:read", "security-settings:read",
]
EVERYTHING = [
    "accounts:read", "accounts:create", "accounts:update",
    "parties:read", "parties:create", "parties:update",
    "journal-entries:read", "journal-entries:create", "journal-entries:update", "journal-entries:delete",
    "attachments:read", "attachments:create", "attachments:delete",
    "accrual-plans:read", "accrual-plans:create", "accrual-plans:update", "accrual-plans:delete",
    "obligations:read", "obligations:update",
    "settlements:create",
    "cheques:read", "cheques:create", "cheques:update",
    "imports:execute",
    "import-batches:read", "import-batches:delete",
    "import-templates:read", "import-templates:create", "import-templates:update", "import-templates:delete",
    "cel-rule-sets:read", "cel-rule-sets:create", "cel-rule-sets:update", "cel-rule-sets:delete",
    "filter-presets:read", "filter-presets:create", "filter-presets:update", "filter-presets:delete",
    "ledger-settings:read", "ledger-settings:update",
    "reports:read",
    "scanner:use",
    "captures:create", "captures:read", "captures:review",
    "loans:read", "loans:manage",
    "backup:export", "backup:import",
    "users:manage",
    "roles:manage",
    "api-keys:create",
    "security-settings:read", "security-settings:update",
]
NOT_FOR_BOOKKEEPERS = {"users:manage", "roles:manage", "security-settings:update", "backup:import"}


@pytest.fixture
def auth(integration_db_url: str) -> Iterator[AuthService]:
    with connect(integration_db_url) as conn:
        conn.execute("DELETE FROM users WHERE username <> 'system'")
        conn.execute("DELETE FROM roles WHERE NOT is_builtin")
        conn.execute("DELETE FROM api_keys")
    service = AuthService(lambda: connect_database(integration_db_url))
    service.create_user("admin", PASSWORD)
    app.dependency_overrides[get_auth_service] = lambda: service
    yield service
    app.dependency_overrides.pop(get_auth_service, None)


def login(c: TestClient, username: str, password: str = PASSWORD):
    return c.post("/auth/login", json={"username": username, "password": password}, headers=ORIGIN)


@pytest.fixture
def admin(auth: AuthService, new_client) -> Iterator[TestClient]:
    with new_client() as c:
        assert login(c, "admin").status_code == 200
        yield c


def role_id(admin: TestClient, name: str) -> int:
    return next(r["id"] for r in admin.get("/roles").json() if r["name"] == name)


def create_role(admin: TestClient, name: str, permissions: list[str]) -> dict:
    r = admin.post("/roles", headers=ORIGIN, json={"name": name, "permissions": permissions})
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def user_with_role(admin: TestClient, auth: AuthService, new_client):
    """``user_with_role(username, role)``: a client signed in as a new User holding the Role named ``role``."""

    def sign_in(username: str, role: str) -> TestClient:
        auth.create_user(username, PASSWORD)
        r = admin.patch(f"/users/{username}", headers=ORIGIN, json={"role_id": role_id(admin, role)})
        assert r.status_code == 200, r.text
        c = new_client()
        assert login(c, username).status_code == 200
        return c

    return sign_in


def test_the_admin_created_by_create_admin_is_an_administrator(admin: TestClient) -> None:
    me = admin.get("/auth/me").json()
    assert me["role"] == "Administrator"
    assert me["permissions"] == EVERYTHING


def test_the_catalogue_lists_every_permission(admin: TestClient) -> None:
    r = admin.get("/permissions")
    assert r.status_code == 200
    assert [p["name"] for p in r.json()] == EVERYTHING
    assert r.json()[0] == {"name": "accounts:read", "resource": "accounts", "action": "read"}


def test_built_in_roles_have_exactly_their_permissions(admin: TestClient) -> None:
    roles = {r["name"]: r for r in admin.get("/roles").json()}
    assert roles["Administrator"]["permissions"] == EVERYTHING
    assert roles["Bookkeeper"]["permissions"] == [p for p in EVERYTHING if p not in NOT_FOR_BOOKKEEPERS]
    assert roles["Viewer"]["permissions"] == READS
    assert roles["System"]["permissions"] == ["backup:export"]
    assert all(roles[n]["is_builtin"] for n in ("Administrator", "Bookkeeper", "Viewer", "System"))
    assert roles["Administrator"]["users"] == ["admin"]
    assert roles["System"]["users"] == ["system"]


@pytest.mark.parametrize("name", ["Administrator", "Bookkeeper", "Viewer", "System"])
def test_built_in_roles_cannot_be_edited_or_deleted(admin: TestClient, name: str) -> None:
    rid = role_id(admin, name)
    r = admin.patch(f"/roles/{rid}", headers=ORIGIN, json={"permissions": ["accounts:read"]})
    assert (r.status_code, r.json()["detail"]) == (409, f"Built-in Role {name!r} can't be edited or deleted.")
    r = admin.delete(f"/roles/{rid}", headers=ORIGIN)
    assert (r.status_code, r.json()["detail"]) == (409, f"Built-in Role {name!r} can't be edited or deleted.")


def test_custom_roles_can_be_created_and_edited(admin: TestClient) -> None:
    created = create_role(admin, "Accountant", ["reports:read", "accounts:read"])
    assert created["name"] == "Accountant"
    assert created["permissions"] == ["accounts:read", "reports:read"]
    assert created["is_builtin"] is False and created["users"] == []
    r = admin.patch(f"/roles/{created['id']}", headers=ORIGIN,
                    json={"name": "Auditor", "permissions": ["journal-entries:read"]})
    assert r.status_code == 200, r.text
    assert (r.json()["name"], r.json()["permissions"]) == ("Auditor", ["journal-entries:read"])
    assert "Auditor" in [role["name"] for role in admin.get("/roles").json()]


@pytest.mark.parametrize("body,status,message", [
    ({"name": "Viewer", "permissions": []}, 409, "Role 'Viewer' already exists."),
    ({"name": "  ", "permissions": []}, 422, "Role name must be 1-64 characters (got 0)."),
    ({"name": "Odd", "permissions": ["accounts:fly"]}, 422, "Unknown permission accounts:fly."),
])
def test_role_creation_is_checked(admin: TestClient, body, status, message) -> None:
    r = admin.post("/roles", headers=ORIGIN, json=body)
    assert (r.status_code, r.json()["detail"]) == (status, message)


def test_an_unassigned_custom_role_can_be_deleted(admin: TestClient) -> None:
    role = create_role(admin, "Temp", [])
    assert admin.delete(f"/roles/{role['id']}", headers=ORIGIN).status_code == 204
    assert "Temp" not in [r["name"] for r in admin.get("/roles").json()]
    r = admin.delete(f"/roles/{role['id']}", headers=ORIGIN)
    assert (r.status_code, r.json()["detail"]) == (404, f"No Role with id {role['id']}.")


def test_deleting_an_assigned_role_returns_409_naming_the_role_and_users(
    admin: TestClient, auth: AuthService, user_with_role,
) -> None:
    create_role(admin, "Accountant", ["reports:read"])
    for name in ("cara", "bea"):
        user_with_role(name, "Accountant").close()
    r = admin.delete(f"/roles/{role_id(admin, 'Accountant')}", headers=ORIGIN)
    assert (r.status_code, r.json()["detail"]) == (
        409, "Role Accountant is still assigned to Users bea, cara.",
    )


def test_a_users_role_limits_what_they_can_do(admin: TestClient, auth: AuthService, user_with_role) -> None:
    create_role(admin, "Accountant", ["accounts:read", "reports:read"])
    with user_with_role("bea", "Accountant") as bea:
        me = bea.get("/auth/me").json()
        assert (me["role"], me["permissions"]) == ("Accountant", ["accounts:read", "reports:read"])
        assert bea.get("/accounts").status_code == 200
        r = bea.post("/accounts", headers=ORIGIN, json={"name": "Cash", "account_type": "asset"})
        assert (r.status_code, r.json()) == (403, {"detail": "Missing permission accounts:create."})
        r = bea.get("/users")
        assert (r.status_code, r.json()) == (403, {"detail": "Missing permission users:manage."})
        assert bea.get("/date-range/resolve", params={"preset": "this-month"}).status_code != 403


def test_editing_a_role_applies_to_its_users_at_once(admin: TestClient, auth: AuthService, user_with_role) -> None:
    role = create_role(admin, "Accountant", ["reports:read"])
    with user_with_role("bea", "Accountant") as bea:
        assert bea.get("/accounts").status_code == 403
        admin.patch(f"/roles/{role['id']}", headers=ORIGIN, json={"permissions": ["accounts:read"]})
        assert bea.get("/accounts").status_code == 200


def test_a_role_change_ends_the_users_sessions(admin: TestClient, auth: AuthService, user_with_role) -> None:
    with user_with_role("bea", "Viewer") as bea:
        r = admin.patch("/users/bea", headers=ORIGIN, json={"role_id": role_id(admin, "Bookkeeper")})
        assert (r.status_code, r.json()["role"]) == (200, "Bookkeeper")
        assert bea.get("/auth/me").status_code == 401
        assert login(bea, "bea").json()["role"] == "Bookkeeper"


def test_reassigning_the_same_role_keeps_sessions(admin: TestClient, auth: AuthService, user_with_role) -> None:
    with user_with_role("bea", "Viewer") as bea:
        admin.patch("/users/bea", headers=ORIGIN, json={"role_id": role_id(admin, "Viewer")})
        assert bea.get("/auth/me").status_code == 200


def test_users_are_listed_with_their_role(admin: TestClient, auth: AuthService, user_with_role) -> None:
    user_with_role("bea", "Viewer").close()
    roles = {u["username"]: u["role"] for u in admin.get("/users").json()}
    assert roles == {"system": "System", "admin": "Administrator", "bea": "Viewer"}


def test_new_users_get_the_role_chosen_at_creation(admin: TestClient) -> None:
    r = admin.post("/users", headers=ORIGIN, json={
        "username": "bea", "role_id": role_id(admin, "Viewer"),
    })
    assert (r.status_code, r.json()["role"]) == (201, "Viewer")


def test_the_system_role_cannot_be_assigned_to_a_person(admin: TestClient, auth: AuthService) -> None:
    auth.create_user("bea", PASSWORD)
    system = role_id(admin, "System")
    message = "The System Role belongs to the System user and can't be assigned to bea."
    r = admin.patch("/users/bea", headers=ORIGIN, json={"role_id": system})
    assert (r.status_code, r.json()["detail"]) == (422, message)
    r = admin.post("/users", headers=ORIGIN, json={
        "username": "cara", "role_id": system,
    })
    assert (r.status_code, r.json()["detail"]) == (
        422, "The System Role belongs to the System user and can't be assigned to cara.",
    )


def test_the_system_user_keeps_the_system_role(admin: TestClient) -> None:
    r = admin.patch("/users/system", headers=ORIGIN, json={"role_id": role_id(admin, "Administrator")})
    assert (r.status_code, r.json()["detail"]) == (409, "The System user can't be edited or disabled.")


def test_an_unknown_role_is_refused(admin: TestClient, auth: AuthService) -> None:
    auth.create_user("bea", PASSWORD)
    r = admin.patch("/users/bea", headers=ORIGIN, json={"role_id": 999999})
    assert (r.status_code, r.json()["detail"]) == (422, "No Role with id 999999.")


def test_the_system_api_key_is_limited_by_the_system_role(
    admin: TestClient, auth: AuthService, integration_db_url: str, new_client,
) -> None:
    key = new_secret()
    auth.ensure_system_key(key.secret)
    with connect(integration_db_url) as conn:
        conn.execute("UPDATE api_keys SET permissions = %s WHERE is_system", (EVERYTHING,))
    bearer = {"Authorization": f"Bearer {key.secret}"}
    with new_client() as c:
        r = c.get("/accounts", headers=bearer)
        assert (r.status_code, r.json()) == (403, {"detail": "Missing permission accounts:read."})
        assert c.post("/backup/export", headers=bearer).status_code == 200


def test_role_changes_are_logged_with_who_made_them(
    admin: TestClient, auth: AuthService, caplog: pytest.LogCaptureFixture,
) -> None:
    auth.create_user("bea", PASSWORD)
    caplog.set_level("INFO", logger="tallybadger.auth")
    role = create_role(admin, "Accountant", ["reports:read"])
    admin.patch(f"/roles/{role['id']}", headers=ORIGIN, json={"name": "Auditor", "permissions": ["accounts:read"]})
    admin.patch("/users/bea", headers=ORIGIN, json={"role_id": role["id"]})
    admin.patch("/users/bea", headers=ORIGIN, json={"role_id": role_id(admin, "Viewer")})
    admin.delete(f"/roles/{role['id']}", headers=ORIGIN)
    messages = [r.getMessage() for r in caplog.records if r.name == "tallybadger.auth"]
    assert messages == [
        "Created Role Accountant with reports:read (by admin)",
        "Updated Role Auditor (was Accountant) to accounts:read (by admin)",
        "Changed Role of User bea from Administrator to Auditor (by admin)",
        "Changed Role of User bea from Auditor to Viewer (by admin)",
        "Deleted Role Auditor (by admin)",
    ]
