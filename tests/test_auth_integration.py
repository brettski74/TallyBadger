"""People sign in (#327): login, Sessions, password changes and CSRF, through HTTP."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from psycopg import connect

from tallybadger.auth.service import AuthService, get_auth_service
from tallybadger.db import connect_database
from tallybadger.main import app

pytestmark = pytest.mark.integration

ORIGIN = {"Origin": "https://testserver"}
PASSWORD = "correct horse battery"


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def auth(integration_db_url: str, clock: Clock) -> Iterator[AuthService]:
    with connect(integration_db_url) as conn:
        conn.execute("DELETE FROM users WHERE username <> 'system'")
    service = AuthService(lambda: connect_database(integration_db_url), clock=clock)
    app.dependency_overrides[get_auth_service] = lambda: service
    yield service
    app.dependency_overrides.pop(get_auth_service, None)


def client() -> TestClient:
    return TestClient(app, base_url="https://testserver")


def login(c: TestClient, username: str = "alice", password: str = PASSWORD):
    return c.post("/auth/login", json={"username": username, "password": password}, headers=ORIGIN)


def test_unauthenticated_requests_to_signed_in_routes_return_401(auth: AuthService) -> None:
    with client() as c:
        r = c.get("/accounts")
    assert r.status_code == 401
    assert r.json() == {"detail": "Sign in required.", "users_exist": False}


def test_public_routes_need_no_sign_in(auth: AuthService) -> None:
    with client() as c:
        assert c.get("/health").status_code == 200


def test_login_me_and_logout(auth: AuthService) -> None:
    auth.create_user("Alice", PASSWORD)
    with client() as c:
        r = login(c, "ALICE")
        assert r.status_code == 200
        assert r.json() == {
            "username": "alice", "role": None, "permissions": [], "must_change_password": False,
        }
        cookie = r.headers["set-cookie"]
        for attribute in ("HttpOnly", "SameSite=strict", "Path=/", "Secure"):
            assert attribute.lower() in cookie.lower()
        assert c.get("/auth/me").json()["username"] == "alice"
        assert c.get("/accounts").status_code != 401
        assert c.post("/auth/logout", headers=ORIGIN).status_code == 204
        assert c.get("/auth/me").status_code == 401


def test_a_session_cookie_is_a_256_bit_token_not_stored_in_clear(auth: AuthService, integration_db_url: str) -> None:
    auth.create_user("alice", PASSWORD)
    with client() as c:
        login(c)
        token = c.cookies["tallybadger_session"]
    assert len(token) >= 43
    with connect(integration_db_url) as conn:
        stored = [bytes(row[0]) for row in conn.execute("SELECT token_hash FROM sessions")]
    assert token.encode() not in stored and len(stored) == 1 and len(stored[0]) == 32


@pytest.mark.parametrize("username,password", [
    ("alice", "wrong password here"), ("nobody", PASSWORD), ("system", ""), ("bob", PASSWORD),
])
def test_failed_logins_do_not_reveal_which_usernames_exist(auth: AuthService, username, password) -> None:
    auth.create_user("alice", PASSWORD)
    auth.create_user("bob", PASSWORD)
    auth.set_active("bob", False)
    with client() as c:
        r = login(c, username, password)
    assert r.status_code == 401
    assert r.json() == {"detail": "Invalid username or password."}
    assert "set-cookie" not in r.headers


def test_session_expires_after_8h_idle(auth: AuthService, clock: Clock) -> None:
    auth.create_user("alice", PASSWORD)
    with client() as c:
        login(c)
        clock.advance(hours=7, minutes=59)
        assert c.get("/auth/me").status_code == 200
        clock.advance(hours=7, minutes=59)
        assert c.get("/auth/me").status_code == 200
        clock.advance(hours=8, seconds=1)
        assert c.get("/auth/me").status_code == 401


def test_session_expires_after_7_days_even_when_active(auth: AuthService, clock: Clock) -> None:
    auth.create_user("alice", PASSWORD)
    with client() as c:
        login(c)
        for _ in range(7 * 24 // 4 - 1):
            clock.advance(hours=4)
            assert c.get("/auth/me").status_code == 200
        clock.advance(hours=4, seconds=1)
        assert c.get("/auth/me").status_code == 401


def test_changing_own_password_ends_other_sessions_only(auth: AuthService) -> None:
    auth.create_user("alice", PASSWORD)
    with client() as desk, client() as laptop:
        login(desk)
        login(laptop)
        r = desk.post("/auth/password", headers=ORIGIN, json={
            "current_password": PASSWORD, "new_password": "a much newer passphrase",
        })
        assert r.status_code == 200
        assert desk.get("/auth/me").status_code == 200
        assert laptop.get("/auth/me").status_code == 401
        assert login(laptop, password=PASSWORD).status_code == 401
        assert login(laptop, password="a much newer passphrase").status_code == 200


@pytest.mark.parametrize("current,new,status,message", [
    ("not my password", "a much newer passphrase", 400, "Current password is incorrect."),
    (PASSWORD, "too short", 422, "Password must be at least 12 characters (got 9)."),
    (PASSWORD, "x" * 1025, 422, "Password must be at most 1024 characters (got 1025)."),
])
def test_password_change_is_checked(auth: AuthService, current, new, status, message) -> None:
    auth.create_user("alice", PASSWORD)
    with client() as c:
        login(c)
        r = c.post("/auth/password", headers=ORIGIN, json={"current_password": current, "new_password": new})
    assert (r.status_code, r.json()["detail"]) == (status, message)


def test_must_change_password_allows_only_me_password_and_logout(auth: AuthService) -> None:
    auth.create_user("alice", PASSWORD, must_change_password=True)
    with client() as c:
        assert login(c).json()["must_change_password"] is True
        r = c.get("/accounts")
        assert r.status_code == 403
        assert r.json()["detail"] == "Password change required: choose a new password before continuing."
        assert c.get("/auth/me").status_code == 200
        r = c.post("/auth/password", headers=ORIGIN, json={
            "current_password": PASSWORD, "new_password": "my very own passphrase",
        })
        assert r.json()["must_change_password"] is False
        assert c.get("/accounts").status_code != 403


def test_reset_password_forces_a_change_and_ends_sessions(auth: AuthService) -> None:
    auth.create_user("alice", PASSWORD)
    with client() as c:
        login(c)
        auth.reset_password("alice", "temporary password 1")
        assert c.get("/auth/me").status_code == 401
        assert login(c, password="temporary password 1").json()["must_change_password"] is True


@pytest.mark.parametrize("headers", [
    {}, {"Origin": "https://evil.example"}, {"Referer": "https://evil.example/page"},
])
def test_cross_origin_unsafe_cookie_requests_are_rejected(auth: AuthService, headers) -> None:
    auth.create_user("alice", PASSWORD)
    with client() as c:
        login(c)
        r = c.post("/auth/logout", headers=headers)
        assert r.status_code == 403
        assert r.json()["detail"].startswith("Cross-origin request refused")
        assert c.get("/auth/me").status_code == 200
        assert c.post("/auth/logout", headers={"Referer": "https://testserver/#journal"}).status_code == 204


def test_login_refuses_a_foreign_origin(auth: AuthService) -> None:
    auth.create_user("alice", PASSWORD)
    with client() as c:
        r = c.post("/auth/login", json={"username": "alice", "password": PASSWORD},
                   headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_401_reports_whether_any_user_exists(auth: AuthService) -> None:
    auth.create_user("alice", PASSWORD)
    with client() as c:
        assert c.get("/auth/me").json() == {"detail": "Sign in required.", "users_exist": True}


def test_login_rehashes_a_hash_with_old_parameters(auth: AuthService, integration_db_url: str) -> None:
    from argon2 import PasswordHasher

    auth.create_user("alice", PASSWORD)
    old = PasswordHasher(time_cost=1, memory_cost=8192).hash(PASSWORD)
    with connect(integration_db_url) as conn:
        conn.execute("UPDATE users SET password_hash = %s WHERE username = 'alice'", (old,))
    with client() as c:
        assert login(c).status_code == 200
    with connect(integration_db_url) as conn:
        (current,) = conn.execute("SELECT password_hash FROM users WHERE username = 'alice'").fetchone()
    assert current != old and PasswordHasher().verify(current, PASSWORD)
