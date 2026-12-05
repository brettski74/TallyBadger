"""People sign in (#327): login, Sessions, password changes and CSRF, through HTTP."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from psycopg import connect

from tallybadger.audit import AUDIT_COLUMNS
from tallybadger.auth.passwords import PasswordPolicyError
from tallybadger.auth.service import AuthService, get_auth_service
from tallybadger.db import connect_database
from tallybadger.main import app

pytestmark = pytest.mark.integration

ORIGIN = {"Origin": "https://testserver"}
PASSWORD = "correct horse battery"
INSTANCE_NAME = "Maple Street Rentals"
RESET_SECURITY_SETTINGS = "DELETE FROM security_settings; INSERT INTO security_settings (id) VALUES (1)"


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
        conn.execute(RESET_SECURITY_SETTINGS)
    service = AuthService(
        lambda: connect_database(integration_db_url), clock=clock, instance_name=INSTANCE_NAME
    )
    app.dependency_overrides[get_auth_service] = lambda: service
    yield service
    app.dependency_overrides.pop(get_auth_service, None)


def login(c: TestClient, username: str = "alice", password: str = PASSWORD):
    return c.post("/auth/login", json={"username": username, "password": password}, headers=ORIGIN)


def test_unauthenticated_requests_to_signed_in_routes_return_401(auth: AuthService, new_client) -> None:
    with new_client() as c:
        r = c.get("/accounts")
    assert r.status_code == 401
    assert r.json() == {"detail": "Sign in required.", "users_exist": False}


def test_public_routes_need_no_sign_in(auth: AuthService, new_client) -> None:
    with new_client() as c:
        assert c.get("/health").status_code == 200


def test_login_me_and_logout(auth: AuthService, new_client) -> None:
    auth.create_user("Alice", PASSWORD)
    with new_client() as c:
        r = login(c, "ALICE")
        assert r.status_code == 200
        body = r.json()
        assert (body["username"], body["role"], body["must_change_password"]) == (
            "alice", "Administrator", False,
        )
        assert "journal-entries:delete" in body["permissions"]
        cookie = r.headers["set-cookie"]
        for attribute in ("HttpOnly", "SameSite=strict", "Path=/", "Secure"):
            assert attribute.lower() in cookie.lower()
        assert c.get("/auth/me").json()["username"] == "alice"
        assert c.get("/accounts").status_code != 401
        assert c.post("/auth/logout", headers=ORIGIN).status_code == 204
        assert c.get("/auth/me").status_code == 401


def test_a_session_cookie_is_a_256_bit_token_not_stored_in_clear(auth: AuthService, integration_db_url: str, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        login(c)
        token = c.cookies["tallybadger_session"]
    assert len(token) >= 43
    with connect(integration_db_url) as conn:
        stored = [bytes(row[0]) for row in conn.execute("SELECT token_hash FROM sessions")]
    assert token.encode() not in stored and len(stored) == 1 and len(stored[0]) == 32


@pytest.mark.parametrize("username,password", [
    ("alice", "wrong password here"), ("nobody", PASSWORD), ("system", ""), ("bob", PASSWORD),
])
def test_failed_logins_do_not_reveal_which_usernames_exist(auth: AuthService, username, password, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    auth.create_user("bob", PASSWORD)
    auth.set_active("bob", False)
    with new_client() as c:
        r = login(c, username, password)
    assert r.status_code == 401
    assert r.json() == {"detail": "Invalid username or password."}
    assert "set-cookie" not in r.headers


def test_session_expires_after_8h_idle(auth: AuthService, clock: Clock, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        login(c)
        clock.advance(hours=7, minutes=59)
        assert c.get("/auth/me").status_code == 200
        clock.advance(hours=7, minutes=59)
        assert c.get("/auth/me").status_code == 200
        clock.advance(hours=8, seconds=1)
        assert c.get("/auth/me").status_code == 401


def test_session_expires_after_7_days_even_when_active(auth: AuthService, clock: Clock, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        login(c)
        for _ in range(7 * 24 // 4 - 1):
            clock.advance(hours=4)
            assert c.get("/auth/me").status_code == 200
        clock.advance(hours=4, seconds=1)
        assert c.get("/auth/me").status_code == 401


def test_changing_own_password_ends_other_sessions_only(auth: AuthService, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as desk, new_client() as laptop:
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
def test_password_change_is_checked(auth: AuthService, current, new, status, message, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        login(c)
        r = c.post("/auth/password", headers=ORIGIN, json={"current_password": current, "new_password": new})
    assert (r.status_code, r.json()["detail"]) == (status, message)


def test_must_change_password_allows_only_me_password_and_logout(auth: AuthService, new_client) -> None:
    auth.create_user("alice", PASSWORD, must_change_password=True)
    with new_client() as c:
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


def test_reset_password_forces_a_change_and_ends_sessions(auth: AuthService, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        login(c)
        temporary = auth.reset_password("alice")
        assert c.get("/auth/me").status_code == 401
        assert login(c, password=PASSWORD).status_code == 401
        assert login(c, password=temporary).json()["must_change_password"] is True


@pytest.mark.parametrize("headers", [
    {}, {"Origin": "https://evil.example"}, {"Referer": "https://evil.example/page"},
])
def test_cross_origin_unsafe_cookie_requests_are_rejected(auth: AuthService, headers, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        login(c)
        r = c.post("/auth/logout", headers=headers)
        assert r.status_code == 403
        assert r.json()["detail"].startswith("Cross-origin request refused")
        assert c.get("/auth/me").status_code == 200
        assert c.post("/auth/logout", headers={"Referer": "https://testserver/#journal"}).status_code == 204


def test_login_refuses_a_foreign_origin(auth: AuthService, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        r = c.post("/auth/login", json={"username": "alice", "password": PASSWORD},
                   headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_401_reports_whether_any_user_exists(auth: AuthService, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        assert c.get("/auth/me").json() == {"detail": "Sign in required.", "users_exist": True}


def test_login_rehashes_a_hash_with_old_parameters(auth: AuthService, integration_db_url: str, new_client) -> None:
    from argon2 import PasswordHasher

    auth.create_user("alice", PASSWORD)
    old = PasswordHasher(time_cost=1, memory_cost=8192).hash(PASSWORD)
    with connect(integration_db_url) as conn:
        conn.execute("UPDATE users SET password_hash = %s WHERE username = 'alice'", (old,))
    with new_client() as c:
        assert login(c).status_code == 200
    with connect(integration_db_url) as conn:
        (current,) = conn.execute("SELECT password_hash FROM users WHERE username = 'alice'").fetchone()
    assert current != old and PasswordHasher().verify(current, PASSWORD)


def change_password(c: TestClient, current: str, new: str):
    return c.post("/auth/password", headers=ORIGIN, json={"current_password": current, "new_password": new})


def set_security(c: TestClient, **changes):
    return c.patch("/security-settings", headers=ORIGIN, json=changes)


def test_changed_session_timeouts_apply_to_existing_sessions(auth: AuthService, clock: Clock, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        login(c)
        assert set_security(c, session_idle_timeout="30m", session_max_lifetime="1h").status_code == 200
        clock.advance(minutes=29)
        assert c.get("/auth/me").status_code == 200
        clock.advance(minutes=30, seconds=1)
        assert c.get("/auth/me").status_code == 401

        r = login(c)
        assert "Max-Age=3600" in r.headers["set-cookie"]
        clock.advance(minutes=25)
        assert c.get("/auth/me").status_code == 200
        clock.advance(minutes=25)
        assert c.get("/auth/me").status_code == 200
        clock.advance(minutes=10, seconds=1)
        assert c.get("/auth/me").status_code == 401


def test_password_check_gives_live_feedback(auth: AuthService, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        login(c)
        weak = c.post("/auth/password-check", headers=ORIGIN, json={"password": "qwertyuiopasdf"})
        strong = c.post("/auth/password-check", headers=ORIGIN, json={"password": "violet tractor 9 orbits"})
    assert weak.status_code == 200
    body = weak.json()
    assert set(body) == {"acceptable", "guesses_log10", "required_log10", "strength", "warning", "suggestions"}
    assert body["strength"].startswith("An identity thief might crack that password in ")
    assert body["strength"].endswith(". We need 3 years.")
    assert body["acceptable"] is False
    assert body["required_log10"] == pytest.approx(11.976, abs=1e-3)
    assert body["guesses_log10"] < body["required_log10"]
    assert body["warning"] and body["suggestions"]
    assert strong.json()["acceptable"] is True


def test_password_check_counts_history_and_is_open_to_a_user_who_must_change(auth: AuthService, new_client) -> None:
    auth.create_user("alice", PASSWORD, must_change_password=True)
    with new_client() as c:
        login(c)
        r = c.post("/auth/password-check", headers=ORIGIN, json={"password": PASSWORD})
    assert r.status_code == 200
    assert r.json()["acceptable"] is False


def test_password_check_for_another_user_judges_their_username_but_not_their_history(auth: AuthService, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    auth.create_user("beatrix", "violet tractor 9 orbits")
    with new_client() as c:
        login(c)
        def check(password: str, username: str | None = None) -> bool:
            body = {"password": password} | ({"username": username} if username else {})
            r = c.post("/auth/password-check", headers=ORIGIN, json=body)
            assert r.status_code == 200
            return r.json()["acceptable"]

        assert check("beatrix2026beatrix") is True
        assert check("beatrix2026beatrix", "beatrix") is False
        assert check("violet tractor 9 orbits", "beatrix") is True
        assert check(PASSWORD, "alice") is False


def test_password_check_for_another_user_needs_users_manage(auth: AuthService, new_client) -> None:
    viewer = next(r["id"] for r in auth.list_roles() if r["name"] == "Viewer")
    auth.create_user("alice", PASSWORD, role_id=viewer)
    auth.create_user("beatrix", "violet tractor 9 orbits")
    with new_client() as c:
        login(c)
        other = c.post("/auth/password-check", headers=ORIGIN,
                       json={"password": "beatrix2026beatrix", "username": "beatrix"})
        own = c.post("/auth/password-check", headers=ORIGIN, json={"password": PASSWORD, "username": "Alice"})
    assert other.status_code == 403
    assert other.json()["detail"] == "Missing permission users:manage."
    assert own.status_code == 200 and own.json()["acceptable"] is False


def test_password_check_needs_a_session(auth: AuthService, new_client) -> None:
    with new_client() as c:
        assert c.post("/auth/password-check", headers=ORIGIN, json={"password": "x"}).status_code == 401


@pytest.mark.parametrize("new", ["alice tallybadger 7", "Maple Street Rentals 1"])
def test_passwords_built_from_the_username_or_instance_name_are_rejected(auth: AuthService, new, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        login(c)
        r = change_password(c, PASSWORD, new)
    assert r.status_code == 422
    assert " might crack that password in " in r.json()["detail"]


def test_new_passwords_must_differ_from_the_last_n(auth: AuthService, new_client) -> None:
    second, third = "violet tractor 9 orbits", "amber kettle 4 sings"
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        login(c)
        assert change_password(c, PASSWORD, second).status_code == 200
        assert change_password(c, second, third).status_code == 200
        r = change_password(c, third, PASSWORD)
        assert (r.status_code, r.json()["detail"]) == (
            422, "Password was used recently: choose one not among your last 3."
        )
        assert set_security(c, password_history=2).status_code == 200
        assert change_password(c, third, PASSWORD).status_code == 200
        assert set_security(c, password_history=0).status_code == 200
        assert change_password(c, PASSWORD, PASSWORD).status_code == 200


def test_temporary_passwords_pass_the_policy_and_stay_out_of_the_history(auth: AuthService) -> None:
    auth.create_user("alice", PASSWORD)
    auth.update_security_settings(password_history=1)
    temporary = auth.reset_password("alice")
    assert len(temporary) == 16
    assert auth.check_password("alice", temporary).acceptable
    assert auth.check_password("alice", PASSWORD).failure == (
        "Password was used recently: choose one not among your last 1."
    )
    auth.update_security_settings(password_min_length=24)
    assert len(auth.reset_password("alice")) == 24
    with pytest.raises(PasswordPolicyError, match="at least 24 characters"):
        auth.create_user("bob", "short")


def test_security_settings_read_and_update(auth: AuthService, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        login(c)
        r = c.get("/security-settings")
        settings = {k: v for k, v in r.json().items() if k not in AUDIT_COLUMNS}
        assert settings == {
            "password_min_length": 12, "password_history": 3, "password_attacker": "identity-thief",
            "password_crack_time": "3y", "session_idle_timeout": "8h", "session_max_lifetime": "7d",
            "password_required_log10": pytest.approx(11.976, abs=1e-3),
        }
        r = set_security(c, password_attacker="Government", password_crack_time="100y", password_min_length=16)
        assert r.status_code == 200
        assert r.json()["password_attacker"] == "government"
        assert r.json()["password_required_log10"] == pytest.approx(18.499, abs=1e-3)
        assert (r.json()["updated_by"], r.json()["updated_via"]) == ("alice", None)
        assert c.get("/security-settings").json()["password_min_length"] == 16
        r = change_password(c, PASSWORD, "violet tractor 9 orbits")
        assert " might crack that password in " in r.json()["detail"]


@pytest.mark.parametrize("changes,message", [
    ({"password_min_length": 7}, "password_min_length must be a whole number from 8 to 128."),
    ({"session_idle_timeout": "2d", "session_max_lifetime": "1d"},
     "session_max_lifetime must be at least session_idle_timeout and at most 365d."),
    ({"password_crack_time": "3w"},
     "Invalid duration '3w': use a whole number above 0 followed by s, m, h, d or y."),
])
def test_security_settings_reject_invalid_values(auth: AuthService, changes, message, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        login(c)
        r = set_security(c, **changes)
        assert (r.status_code, r.json()["detail"]) == (422, message)
        assert c.get("/security-settings").json()["session_max_lifetime"] == "7d"


def test_security_settings_need_a_session(auth: AuthService, new_client) -> None:
    with new_client() as c:
        assert c.get("/security-settings").status_code == 401


def fail_logins(c: TestClient, times: int, username: str = "alice") -> None:
    for _ in range(times):
        assert login(c, username, "wrong password here").status_code == 401


def test_after_5_failures_the_next_attempt_waits_a_second_even_with_the_right_password(
    auth: AuthService, clock: Clock, new_client,
) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        fail_logins(c, 5)
        r = login(c)
        assert r.status_code == 429
        assert r.json() == {"detail": "Too many failed sign-ins. Try again in 1 second."}
        assert r.headers["retry-after"] == "1"
        assert "set-cookie" not in r.headers
        clock.advance(seconds=1)
        assert login(c).status_code == 200


def test_each_further_failure_doubles_the_wait(auth: AuthService, clock: Clock, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        fail_logins(c, 5)
        for wait in (1, 2, 4, 8, 16):
            clock.advance(seconds=wait - 0.5)
            r = login(c, password="wrong password here")
            assert (r.status_code, r.headers["retry-after"]) == (429, "1")
            clock.advance(seconds=0.5)
            assert login(c, password="wrong password here").status_code == 401


def test_the_wait_stops_doubling_at_15_minutes(auth: AuthService, clock: Clock, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        fail_logins(c, 5)
        for wait in (1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 900, 900, 900):
            r = login(c, password="wrong password here")
            assert (r.status_code, r.headers["retry-after"]) == (429, str(wait))
            clock.advance(seconds=wait)
            assert login(c, password="wrong password here").status_code == 401
        r = login(c)
        assert r.json() == {"detail": "Too many failed sign-ins. Try again in 15 minutes."}
        clock.advance(minutes=15)
        assert login(c).status_code == 200


def test_a_successful_login_clears_the_usernames_count(auth: AuthService, clock: Clock, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client(client=("10.0.0.1", 50000)) as desk, new_client(client=("10.0.0.2", 50000)) as laptop:
        fail_logins(desk, 5)
        clock.advance(seconds=1)
        assert login(laptop).status_code == 200
        fail_logins(laptop, 5)
        assert login(laptop).status_code == 429


def test_counts_are_kept_per_username_and_per_ip_independently(auth: AuthService, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    auth.create_user("bob", PASSWORD)
    with new_client(client=("10.0.0.1", 50000)) as desk, new_client(client=("10.0.0.2", 50000)) as laptop:
        fail_logins(desk, 5, "ALICE")
        assert login(desk, "bob").status_code == 429
        assert login(laptop, "alice").status_code == 429
        assert login(laptop, "bob").status_code == 200


def test_a_throttled_response_does_not_reveal_whether_the_username_exists(auth: AuthService, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    replies = []
    for n, username in enumerate(("alice", "nobody")):
        with new_client(client=(f"10.0.0.{n}", 50000)) as c:
            fail_logins(c, 5, username)
            r = login(c, username)
            replies.append((r.status_code, r.json(), r.headers["retry-after"]))
    assert replies[0] == replies[1] == (
        429, {"detail": "Too many failed sign-ins. Try again in 1 second."}, "1",
    )


def test_throttling_only_slows_sign_in_not_signed_in_requests(auth: AuthService, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as signed_in, new_client() as guesser:
        assert login(signed_in).status_code == 200
        fail_logins(guesser, 5)
        assert login(guesser).status_code == 429
        assert signed_in.get("/auth/me").status_code == 200
        assert signed_in.get("/accounts").status_code == 200


def test_behind_a_proxy_failures_count_against_the_forwarded_ip(
    auth: AuthService, monkeypatch: pytest.MonkeyPatch, new_client,
) -> None:
    from tallybadger.core.config import get_settings
    from tallybadger.main import create_app

    monkeypatch.setenv("TALLYBADGER_TLS", "proxy")
    get_settings.cache_clear()
    try:
        proxied = create_app()
    finally:
        get_settings.cache_clear()
    proxied.dependency_overrides[get_auth_service] = lambda: auth
    auth.create_user("alice", PASSWORD)
    auth.create_user("bob", PASSWORD)

    def login_via_proxy(c: TestClient, username: str, password: str, client_ip: str):
        return c.post("/auth/login", json={"username": username, "password": password},
                      headers={**ORIGIN, "X-Forwarded-For": f"203.0.113.9, {client_ip}"})

    with new_client(proxied, client=("127.0.0.1", 50000)) as c:
        for _ in range(5):
            assert login_via_proxy(c, "alice", "wrong password here", "192.168.1.20").status_code == 401
        assert login_via_proxy(c, "bob", PASSWORD, "192.168.1.20").status_code == 429
        assert login_via_proxy(c, "bob", PASSWORD, "192.168.1.21").status_code == 200
