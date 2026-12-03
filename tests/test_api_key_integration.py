"""System API key and Bearer auth for the nightly backup (#328), through HTTP."""

from __future__ import annotations

import gzip
from collections.abc import Iterator
from datetime import timedelta

import pytest
from psycopg import connect
from psycopg.rows import dict_row

from tallybadger.auth.api_keys import new_secret
from tallybadger.auth.service import AuthService, get_auth_service
from tallybadger.core.config import get_settings
from tallybadger.db import connect_database
from tallybadger.main import app

pytestmark = pytest.mark.integration

ORIGIN = {"Origin": "https://testserver"}
PASSWORD = "correct horse battery"
EXPORT = "/backup/export?export_type=configuration"


@pytest.fixture
def db_url(integration_db_url: str) -> str:
    with connect(integration_db_url) as conn:
        conn.execute("DELETE FROM api_keys")
        conn.execute("DELETE FROM users WHERE username <> 'system'")
    return integration_db_url


@pytest.fixture
def auth(db_url: str) -> Iterator[AuthService]:
    service = AuthService(lambda: connect_database(db_url, row_factory=dict_row))
    app.dependency_overrides[get_auth_service] = lambda: service
    yield service
    app.dependency_overrides.pop(get_auth_service, None)


def bearer(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


def session_count(db_url: str) -> int:
    with connect(db_url) as conn:
        return conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]


def system_keys(db_url: str) -> list[tuple]:
    with connect(db_url) as conn:
        return conn.execute(
            """
            SELECT k.key_id, u.username, k.permissions, k.revoked_at IS NULL, k.last_used_at IS NOT NULL
            FROM api_keys k JOIN users u ON u.id = k.user_id WHERE k.is_system ORDER BY k.id
            """
        ).fetchall()


def test_system_key_exports_a_snapshot_without_origin_or_session(auth: AuthService, db_url: str, new_client) -> None:
    key = new_secret()
    auth.ensure_system_key(key.secret)

    with new_client() as c:
        r = c.post(EXPORT, headers=bearer(key.secret))

    assert r.status_code == 200, r.text
    assert gzip.decompress(r.content)
    assert "set-cookie" not in r.headers
    assert session_count(db_url) == 0
    assert system_keys(db_url) == [(key.key_id, "system", ["backup:export"], True, True)]


def test_system_key_is_refused_on_every_other_route(auth: AuthService, new_client) -> None:
    key = new_secret()
    auth.ensure_system_key(key.secret)

    with new_client() as c:
        for method, path, permission in [("GET", "/accounts", "accounts:read"),
                                         ("POST", "/backup/import", "backup:import")]:
            r = c.request(method, path, headers=bearer(key.secret) | ORIGIN)
            assert r.status_code == 403, (method, path, r.text)
            assert r.json() == {"detail": f"Missing permission {permission}."}
        for method, path in [("GET", "/auth/me"), ("POST", "/auth/logout")]:
            r = c.request(method, path, headers=bearer(key.secret) | ORIGIN)
            assert r.status_code == 403, (method, path, r.text)
            assert r.json() == {"detail": f"API key refused: {method} {path} needs a signed-in User."}


def test_a_bearer_secret_never_signs_in_through_the_login_route(auth: AuthService, db_url: str, new_client) -> None:
    key = new_secret()
    auth.ensure_system_key(key.secret)
    with new_client() as c:
        r = c.post("/auth/login", json={"username": "system", "password": key.secret},
                   headers=bearer(key.secret) | ORIGIN)
    assert r.status_code == 401
    assert session_count(db_url) == 0


@pytest.mark.parametrize("secret", ["", "not-a-key", new_secret().secret])
def test_malformed_or_unknown_bearer_secrets_return_401(auth: AuthService, secret: str, new_client) -> None:
    auth.ensure_system_key(new_secret().secret)
    with new_client() as c:
        r = c.post(EXPORT, headers={"Authorization": f"Bearer {secret}"})
    assert r.status_code == 401
    assert r.json() == {"detail": "Invalid API key: unknown, revoked or expired."}
    assert r.headers["www-authenticate"] == "Bearer"


def test_a_wrong_secret_for_a_real_key_id_is_refused(auth: AuthService, new_client) -> None:
    key = new_secret()
    auth.ensure_system_key(key.secret)
    forged = key.secret[:-1] + ("A" if key.secret[-1] != "A" else "B")
    with new_client() as c:
        assert c.post(EXPORT, headers=bearer(forged)).status_code == 401


def test_expired_and_revoked_keys_are_refused(auth: AuthService, db_url: str, new_client) -> None:
    key = new_secret()
    auth.ensure_system_key(key.secret)
    with new_client() as c:
        with connect(db_url) as conn:
            conn.execute("UPDATE api_keys SET expires_at = NOW() - INTERVAL '1 second'")
        assert c.post(EXPORT, headers=bearer(key.secret)).status_code == 401
        with connect(db_url) as conn:
            conn.execute("UPDATE api_keys SET expires_at = NULL, revoked_at = NOW()")
        assert c.post(EXPORT, headers=bearer(key.secret)).status_code == 401


def test_rotating_the_system_key_invalidates_the_old_secret(auth: AuthService, db_url: str, new_client) -> None:
    old, new = new_secret(), new_secret()
    auth.ensure_system_key(old.secret)
    auth.ensure_system_key(new.secret)

    with new_client() as c:
        assert c.post(EXPORT, headers=bearer(old.secret)).status_code == 401
        assert c.post(EXPORT, headers=bearer(new.secret)).status_code == 200
    assert [(k[0], k[3]) for k in system_keys(db_url)] == [(old.key_id, False), (new.key_id, True)]


def test_startup_creates_the_configured_key_and_revokes_a_stale_one(
    auth: AuthService, db_url: str, monkeypatch: pytest.MonkeyPatch, new_client
) -> None:
    stale, configured = new_secret(), new_secret()
    auth.ensure_system_key(stale.secret)
    monkeypatch.setenv("TALLYBADGER_SERVICE_API_KEY", configured.secret)
    get_settings.cache_clear()
    try:
        with new_client() as c:
            assert c.post(EXPORT, headers=bearer(stale.secret)).status_code == 401
            assert c.post(EXPORT, headers=bearer(configured.secret)).status_code == 200
    finally:
        monkeypatch.delenv("TALLYBADGER_SERVICE_API_KEY")
        get_settings.cache_clear()
    assert [(k[0], k[3]) for k in system_keys(db_url)] == [(stale.key_id, False), (configured.key_id, True)]


def test_startup_keeps_the_key_when_the_configured_secret_is_unchanged(
    auth: AuthService, db_url: str, monkeypatch: pytest.MonkeyPatch, new_client
) -> None:
    key = new_secret()
    monkeypatch.setenv("TALLYBADGER_SERVICE_API_KEY", key.secret)
    get_settings.cache_clear()
    try:
        for _ in range(2):
            with new_client() as c:
                assert c.post(EXPORT, headers=bearer(key.secret)).status_code == 200
    finally:
        monkeypatch.delenv("TALLYBADGER_SERVICE_API_KEY")
        get_settings.cache_clear()
    assert [(k[0], k[3]) for k in system_keys(db_url)] == [(key.key_id, True)]


def test_a_signed_in_user_still_exports_with_a_cookie(auth: AuthService, new_client) -> None:
    auth.create_user("alice", PASSWORD)
    with new_client() as c:
        assert c.post("/auth/login", json={"username": "alice", "password": PASSWORD},
                      headers=ORIGIN).status_code == 200
        assert c.post(EXPORT, headers=ORIGIN).status_code == 200
        assert c.post(EXPORT).status_code == 403


def test_bearer_requests_are_never_throttled(auth: AuthService, new_client) -> None:
    key = new_secret()
    auth.ensure_system_key(key.secret)
    with new_client() as c:
        for _ in range(10):
            assert c.post(EXPORT, headers=bearer(new_secret().secret)).status_code == 401
        assert c.post(EXPORT, headers=bearer(key.secret)).status_code == 200


def test_system_key_ignores_a_password_change_flag(auth: AuthService, db_url: str, new_client) -> None:
    key = new_secret()
    auth.ensure_system_key(key.secret)
    with connect(db_url) as conn:
        conn.execute("UPDATE users SET must_change_password = TRUE WHERE username = 'system'")
    try:
        with new_client() as c:
            assert c.post(EXPORT, headers=bearer(key.secret)).status_code == 200
    finally:
        with connect(db_url) as conn:
            conn.execute("UPDATE users SET must_change_password = FALSE WHERE username = 'system'")
