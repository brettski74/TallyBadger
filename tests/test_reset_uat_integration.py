"""``python -m tallybadger.backup.reset_uat``: tbad reset-uat's in-process import (#336)."""

from __future__ import annotations

import io

import pytest
from psycopg.rows import dict_row

import tallybadger.core.config as core_config
from tallybadger.audit import Actor
from tallybadger.auth.service import AuthService
from tallybadger.backup import reset_uat
from tallybadger.backup.snapshot import export_snapshot
from tallybadger.db import connect_database
from tallybadger.db_migrations import apply_sql_migrations

from test_snapshot_user_data_integration import PASSWORD, _accounts, _wipe

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module", autouse=True)
def migrated(integration_db_url: str) -> None:
    apply_sql_migrations(integration_db_url)


@pytest.fixture(autouse=True)
def target_database(integration_db_url: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TALLYBADGER_DATABASE_URL", integration_db_url)
    core_config.get_settings.cache_clear()
    _wipe(integration_db_url)
    yield
    _wipe(integration_db_url)
    core_config.get_settings.cache_clear()


def _connect(db_url: str):
    return connect_database(db_url, row_factory=dict_row)


def _usernames(db_url: str) -> list[str]:
    with _connect(db_url) as conn:
        rows = conn.execute("SELECT username FROM users WHERE username <> 'system' ORDER BY 1")
        return [row["username"] for row in rows.fetchall()]


def _prod_snapshot(db_url: str, auth: AuthService) -> bytes:
    auth.create_user("prodclerk", PASSWORD)
    with _connect(db_url) as conn:
        conn.execute("INSERT INTO accounts (name, type) VALUES ('Prod cash', 'asset')")
        archive = export_snapshot(conn, "complete")
    _wipe(db_url)
    auth.create_user("uatclerk", PASSWORD)
    with _connect(db_url) as conn:
        conn.execute("INSERT INTO accounts (name, type) VALUES ('UAT cash', 'asset')")
    return archive


def _run(monkeypatch: pytest.MonkeyPatch, archive: bytes, *args: str, kind: str = "uat") -> int:
    monkeypatch.setattr(reset_uat, "running_instance_kind", lambda: kind)
    stdin = type("Stdin", (), {"buffer": io.BufferedReader(io.BytesIO(archive))})()
    monkeypatch.setattr(reset_uat.sys, "stdin", stdin)
    try:
        return reset_uat.main(list(args))
    except SystemExit as exc:
        return exc.code


@pytest.fixture
def auth(integration_db_url: str) -> AuthService:
    return AuthService(lambda: _connect(integration_db_url)).acting_as(Actor("owner", "laptop"))


def test_reset_uat_erase_reloads_data_and_keeps_uat_users(
    integration_db_url: str, auth: AuthService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = _prod_snapshot(integration_db_url, auth)

    assert _run(monkeypatch, archive) == 0

    assert [a["name"] for a in _accounts(integration_db_url)] == ["Prod cash"]
    assert _usernames(integration_db_url) == ["uatclerk"]


def test_reset_uat_with_users_also_restores_users(
    integration_db_url: str, auth: AuthService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = _prod_snapshot(integration_db_url, auth)

    assert _run(monkeypatch, archive, "--with-users") == 0

    assert [a["name"] for a in _accounts(integration_db_url)] == ["Prod cash"]
    assert _usernames(integration_db_url) == ["prodclerk"]


@pytest.mark.parametrize("kind", ["prod", None])
def test_reset_uat_refuses_unless_the_running_instance_is_uat(
    integration_db_url: str, auth: AuthService, monkeypatch: pytest.MonkeyPatch,
    kind: str | None,
) -> None:
    archive = _prod_snapshot(integration_db_url, auth)

    outcome = _run(monkeypatch, archive, kind=kind)

    assert outcome not in (0, None)
    assert [a["name"] for a in _accounts(integration_db_url)] == ["UAT cash"]
    if kind == "prod":
        assert "reset-uat refuses to reset a Prod instance" in str(outcome)
