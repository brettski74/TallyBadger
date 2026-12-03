"""`tallybadger-admin` create-admin / reset-password / users-exist against Postgres (#327)."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient
from psycopg import connect

from tallybadger.auth.service import AuthService, get_auth_service
from tallybadger.db import connect_database
from tallybadger.main import app

pytestmark = pytest.mark.integration


@pytest.fixture
def admin(integration_db_url: str):
    with connect(integration_db_url) as conn:
        conn.execute("DELETE FROM users WHERE username <> 'system'")
    env = {**os.environ, "TALLYBADGER_DATABASE_URL": integration_db_url}

    def run(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            [sys.executable, "-m", "tallybadger.auth.admin_cli", *args],
            input=stdin, capture_output=True, text=True, env=env, check=False,
        )

    return run


@pytest.fixture
def web(integration_db_url: str):
    app.dependency_overrides[get_auth_service] = lambda: AuthService(
        lambda: connect_database(integration_db_url)
    )
    yield TestClient(app, base_url="https://testserver")
    app.dependency_overrides.pop(get_auth_service, None)


def _login(web: TestClient, username: str, password: str):
    return web.post("/auth/login", json={"username": username, "password": password})


def test_create_admin_then_sign_in(admin, web) -> None:
    assert admin("users-exist").stdout == "no\n"
    r = admin("create-admin", "--username", "Owner", stdin="owner passphrase\nowner passphrase\n")
    assert r.returncode == 0, r.stderr
    assert "Created User owner" in r.stdout
    assert admin("users-exist").stdout == "yes\n"
    assert _login(web, "owner", "owner passphrase").json()["must_change_password"] is False


def test_create_admin_defaults_to_admin(admin, web) -> None:
    assert admin("create-admin", stdin="admin passphrase\nadmin passphrase\n").returncode == 0
    assert _login(web, "admin", "admin passphrase").status_code == 200


@pytest.mark.parametrize("stdin,message", [
    ("short\nshort\n", "Password must be at least 12 characters (got 5)."),
    ("owner passphrase\nowner passphrasE\n", "The passwords do not match."),
])
def test_create_admin_rejects_bad_passwords_with_status_2(admin, stdin, message) -> None:
    r = admin("create-admin", stdin=stdin)
    assert (r.returncode, r.stderr.strip()) == (2, message)
    assert admin("users-exist").stdout == "no\n"


@pytest.mark.parametrize("username,message", [
    ("system", "Username 'system' is reserved for the System user."),
    ("ab", "Invalid username 'ab': use 3-32 characters from a-z, 0-9, '.', '_' and '-'."),
])
def test_create_admin_rejects_bad_usernames(admin, username, message) -> None:
    r = admin("create-admin", "--username", username, stdin="owner passphrase\nowner passphrase\n")
    assert (r.returncode, r.stderr.strip()) == (1, message)


def test_reset_password_forces_change_and_ends_sessions(admin, web) -> None:
    admin("create-admin", stdin="admin passphrase\nadmin passphrase\n")
    _login(web, "admin", "admin passphrase")
    r = admin("reset-password", "admin", stdin="temporary pass 1\ntemporary pass 1\n")
    assert r.returncode == 0, r.stderr
    assert web.get("/auth/me").status_code == 401
    assert _login(web, "admin", "temporary pass 1").json()["must_change_password"] is True


def test_reset_password_for_unknown_user(admin) -> None:
    r = admin("reset-password", "nobody", stdin="temporary pass 1\ntemporary pass 1\n")
    assert (r.returncode, r.stderr.strip()) == (1, "No User named 'nobody'.")
