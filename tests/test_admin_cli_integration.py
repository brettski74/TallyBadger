"""`tallybadger-admin` create-admin / reset-password / users-exist / ensure-dev-user against Postgres (#327)."""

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

RESET_SECURITY_SETTINGS = "DELETE FROM security_settings; INSERT INTO security_settings (id) VALUES (1)"


@pytest.fixture
def admin(integration_db_url: str):
    with connect(integration_db_url) as conn:
        conn.execute("DELETE FROM users WHERE username <> 'system'")
        conn.execute(RESET_SECURITY_SETTINGS)
    env = {**os.environ, "TALLYBADGER_DATABASE_URL": integration_db_url}

    def run(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            [sys.executable, "-m", "tallybadger.auth.admin_cli", *args],
            input=stdin, capture_output=True, text=True, env=env, check=False,
        )

    return run


@pytest.fixture
def web(integration_db_url: str, new_client):
    app.dependency_overrides[get_auth_service] = lambda: AuthService(
        lambda: connect_database(integration_db_url)
    )
    yield new_client()
    app.dependency_overrides.pop(get_auth_service, None)


def _login(web: TestClient, username: str, password: str):
    return web.post("/auth/login", json={"username": username, "password": password})


def test_create_admin_then_sign_in(admin, web) -> None:
    assert admin("users-exist").stdout == "no\n"
    r = admin("create-admin", "--username", "Owner", stdin="owner violet tractor\nowner violet tractor\n")
    assert r.returncode == 0, r.stderr
    assert "Created User owner" in r.stdout
    assert admin("users-exist").stdout == "yes\n"
    assert _login(web, "owner", "owner violet tractor").json()["must_change_password"] is False


def test_users_exist_names_one_user(admin) -> None:
    assert admin("users-exist", "dev").stdout == "no\n"
    assert admin("ensure-dev-user", "dev", stdin="dev violet tractor orbit\n").returncode == 0
    assert admin("users-exist", "dev").stdout == "yes\n"
    assert admin("users-exist", "Dev").stdout == "yes\n"
    assert admin("users-exist", "owner").stdout == "no\n"


def test_create_admin_defaults_to_admin(admin, web) -> None:
    assert admin("create-admin", stdin="admin violet tractor\nadmin violet tractor\n").returncode == 0
    assert _login(web, "admin", "admin violet tractor").status_code == 200


@pytest.mark.parametrize("stdin,message", [
    ("short\nshort\n", "Password must be at least 12 characters (got 5)."),
    ("owner violet tractor\nowner violet tractoR\n", "The passwords do not match."),
])
def test_create_admin_rejects_bad_passwords_with_status_2(admin, stdin, message) -> None:
    r = admin("create-admin", stdin=stdin)
    assert (r.returncode, r.stderr.strip()) == (2, message)
    assert admin("users-exist").stdout == "no\n"


def test_create_admin_rejects_a_password_built_from_the_username(admin) -> None:
    r = admin("create-admin", "--username", "owner", stdin="owner owner owner owner\nowner owner owner owner\n")
    assert r.returncode == 2
    assert r.stderr.startswith("Password is too easy to guess")
    assert admin("users-exist").stdout == "no\n"


def test_create_admin_follows_the_security_settings(admin, integration_db_url: str) -> None:
    with connect(integration_db_url) as conn:
        conn.execute("UPDATE security_settings SET password_min_length = 24")
    r = admin("create-admin", stdin="admin violet tractor\nadmin violet tractor\n")
    assert (r.returncode, r.stderr.strip()) == (2, "Password must be at least 24 characters (got 20).")


def test_reset_password_refuses_a_recent_password(admin) -> None:
    admin("create-admin", stdin="admin violet tractor\nadmin violet tractor\n")
    r = admin("reset-password", "admin", stdin="admin violet tractor\nadmin violet tractor\n")
    assert (r.returncode, r.stderr.strip()) == (
        2, "Password was used recently: choose one not among your last 3."
    )


@pytest.mark.parametrize("username,message", [
    ("system", "Username 'system' is reserved for the System user."),
    ("ab", "Invalid username 'ab': use 3-32 characters from a-z, 0-9, '.', '_' and '-'."),
])
def test_create_admin_rejects_bad_usernames(admin, username, message) -> None:
    r = admin("create-admin", "--username", username, stdin="owner violet tractor\nowner violet tractor\n")
    assert (r.returncode, r.stderr.strip()) == (1, message)


def test_reset_password_forces_change_and_ends_sessions(admin, web) -> None:
    admin("create-admin", stdin="admin violet tractor\nadmin violet tractor\n")
    _login(web, "admin", "admin violet tractor")
    r = admin("reset-password", "admin", stdin="temporary violet tractor 1\ntemporary violet tractor 1\n")
    assert r.returncode == 0, r.stderr
    assert web.get("/auth/me").status_code == 401
    assert _login(web, "admin", "temporary violet tractor 1").json()["must_change_password"] is True


def test_reset_password_for_unknown_user(admin) -> None:
    r = admin("reset-password", "nobody", stdin="temporary violet tractor 1\ntemporary violet tractor 1\n")
    assert (r.returncode, r.stderr.strip()) == (1, "No User named 'nobody'.")
