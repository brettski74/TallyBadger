"""Users admin page (#329): create, list, disable and reset Users through HTTP."""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from psycopg import connect

from tallybadger.auth.service import AuthService, get_auth_service
from tallybadger.db import connect_database
from tallybadger.main import app

pytestmark = pytest.mark.integration

ORIGIN = {"Origin": "https://testserver"}
ADMIN_PASSWORD = "correct horse battery"


@pytest.fixture
def auth(integration_db_url: str) -> Iterator[AuthService]:
    with connect(integration_db_url) as conn:
        conn.execute("DELETE FROM users WHERE username <> 'system'")
    service = AuthService(lambda: connect_database(integration_db_url))
    service.create_user("admin", ADMIN_PASSWORD)
    app.dependency_overrides[get_auth_service] = lambda: service
    yield service
    app.dependency_overrides.pop(get_auth_service, None)


def login(c: TestClient, username: str, password: str):
    return c.post("/auth/login", json={"username": username, "password": password}, headers=ORIGIN)


@pytest.fixture
def admin(auth: AuthService, new_client) -> Iterator[TestClient]:
    with new_client() as c:
        assert login(c, "admin", ADMIN_PASSWORD).status_code == 200
        yield c


def viewer(admin: TestClient) -> int:
    return next(r["id"] for r in admin.get("/roles").json() if r["name"] == "Viewer")


def is_temporary_password(password: str) -> bool:
    return (re.fullmatch(r"[A-Za-z0-9]{16,}", password) is not None
            and re.search("[A-Z]", password) is not None
            and re.search("[a-z]", password) is not None
            and re.search("[0-9]", password) is not None)


def create(admin: TestClient, username: str = "bea"):
    return admin.post("/users", headers=ORIGIN, json={"username": username, "role_id": viewer(admin)})


def test_created_user_gets_a_random_temporary_password_and_must_change_it(admin: TestClient, new_client) -> None:
    r = admin.post("/users", headers=ORIGIN, json={"username": "Bea", "role_id": viewer(admin)})
    assert r.status_code == 201, r.text
    assert r.json()["username"] == "bea"
    temporary = r.json()["temporary_password"]
    assert is_temporary_password(temporary), temporary
    assert "temporary_password" not in next(u for u in admin.get("/users").json() if u["username"] == "bea")
    with new_client() as bea:
        assert login(bea, "bea", temporary).json()["must_change_password"] is True
        assert bea.get("/accounts").status_code == 403
        r = bea.post("/auth/password", headers=ORIGIN, json={"new_password": "bea's own passphrase"})
        assert r.status_code == 200, r.text
        assert r.json()["must_change_password"] is False
        assert bea.get("/accounts").status_code == 200


def test_a_temporary_password_works_for_one_sign_in(admin: TestClient, new_client) -> None:
    temporary = create(admin).json()["temporary_password"]
    with new_client() as first:
        assert login(first, "bea", temporary).status_code == 200
        with new_client() as second:
            assert login(second, "bea", temporary).status_code == 401
        assert first.get("/auth/me").json()["must_change_password"] is True


def test_every_temporary_password_is_different(admin: TestClient) -> None:
    first = create(admin, "bea").json()["temporary_password"]
    second = create(admin, "cara").json()["temporary_password"]
    third = admin.post("/users/bea/password", headers=ORIGIN).json()["temporary_password"]
    assert len({first, second, third}) == 3


def test_temporary_passwords_meet_the_minimum_length(admin: TestClient, auth: AuthService) -> None:
    auth.update_security_settings(password_min_length=40)
    try:
        temporary = create(admin).json()["temporary_password"]
    finally:
        auth.update_security_settings(password_min_length=12)
    assert len(temporary) == 40 and is_temporary_password(temporary)


def test_users_are_listed_with_their_status_and_the_system_user_first(admin: TestClient) -> None:
    create(admin)
    r = admin.get("/users")
    assert r.status_code == 200
    summary = [(u["username"], u["is_system"], u["is_active"], u["must_change_password"]) for u in r.json()]
    assert summary == [
        ("system", True, True, False),
        ("admin", False, True, False),
        ("bea", False, True, True),
    ]


def test_disabling_a_user_ends_their_sessions_and_blocks_login(admin: TestClient, auth: AuthService, new_client) -> None:
    auth.create_user("bea", ADMIN_PASSWORD)
    with new_client() as bea:
        login(bea, "bea", ADMIN_PASSWORD)
        r = admin.patch("/users/bea", headers=ORIGIN, json={"is_active": False})
        assert r.status_code == 200, r.text
        assert r.json()["is_active"] is False
        assert bea.get("/auth/me").status_code == 401
        assert login(bea, "bea", ADMIN_PASSWORD).status_code == 401


def test_a_disabled_user_can_be_enabled_again(admin: TestClient, auth: AuthService, new_client) -> None:
    auth.create_user("bea", ADMIN_PASSWORD)
    admin.patch("/users/bea", headers=ORIGIN, json={"is_active": False})
    assert admin.patch("/users/bea", headers=ORIGIN, json={"is_active": True}).json()["is_active"] is True
    with new_client() as bea:
        assert login(bea, "bea", ADMIN_PASSWORD).status_code == 200


def test_you_cannot_disable_yourself(admin: TestClient) -> None:
    r = admin.patch("/users/admin", headers=ORIGIN, json={"is_active": False})
    assert (r.status_code, r.json()["detail"]) == (409, "You can't disable your own User.")
    assert admin.get("/auth/me").status_code == 200


def test_admin_reset_ends_sessions_and_forces_a_change_at_next_login(admin: TestClient, auth: AuthService, new_client) -> None:
    auth.create_user("bea", "bea's own passphrase")
    with new_client() as bea:
        login(bea, "bea", "bea's own passphrase")
        r = admin.post("/users/bea/password", headers=ORIGIN)
        assert r.status_code == 200, r.text
        assert r.json()["must_change_password"] is True
        temporary = r.json()["temporary_password"]
        assert is_temporary_password(temporary), temporary
        assert bea.get("/auth/me").status_code == 401
        assert login(bea, "bea", "bea's own passphrase").status_code == 401
        assert login(bea, "bea", temporary).json()["must_change_password"] is True
        assert bea.get("/accounts").status_code == 403


@pytest.mark.parametrize("method,path,body", [
    ("PATCH", "/users/system", {"is_active": False}),
    ("POST", "/users/system/password", None),
])
def test_the_system_user_cannot_be_edited_or_disabled(admin: TestClient, method, path, body) -> None:
    r = admin.request(method, path, headers=ORIGIN, json=body)
    assert (r.status_code, r.json()["detail"]) == (409, "The System user can't be edited or disabled.")
    system = next(u for u in admin.get("/users").json() if u["username"] == "system")
    assert system["is_active"] is True and system["must_change_password"] is False


@pytest.mark.parametrize("body,status,message", [
    ({"username": "admin"}, 409, "User 'admin' already exists."),
    ({"username": "system"}, 409, "Username 'system' is reserved for the System user."),
    ({"username": "x"}, 422, "Invalid username 'x': use 3-32 characters from a-z, 0-9, '.', '_' and '-'."),
])
def test_user_creation_is_checked(admin: TestClient, body, status, message) -> None:
    r = admin.post("/users", headers=ORIGIN, json=body | {"role_id": viewer(admin)})
    assert (r.status_code, r.json()["detail"]) == (status, message)


@pytest.mark.parametrize("method,path,body", [
    ("PATCH", "/users/nobody", {"is_active": False}),
    ("POST", "/users/nobody/password", None),
])
def test_unknown_users_are_not_found(admin: TestClient, method, path, body) -> None:
    r = admin.request(method, path, headers=ORIGIN, json=body)
    assert (r.status_code, r.json()["detail"]) == (404, "No User named 'nobody'.")


def test_creation_disable_and_reset_are_logged_with_who_did_them(
    admin: TestClient, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO", logger="tallybadger.auth")
    created = create(admin).json()["temporary_password"]
    admin.patch("/users/bea", headers=ORIGIN, json={"is_active": False})
    admin.patch("/users/bea", headers=ORIGIN, json={"is_active": True})
    reset = admin.post("/users/bea/password", headers=ORIGIN).json()["temporary_password"]
    messages = [r.getMessage() for r in caplog.records if r.name == "tallybadger.auth"]
    assert messages == [
        "Created User bea with Role Viewer (by admin)",
        "Disabled User bea (by admin)",
        "Enabled User bea (by admin)",
        "Reset password for User bea (by admin)",
    ]
    assert created not in caplog.text and reset not in caplog.text
