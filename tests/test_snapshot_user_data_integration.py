"""Snapshot format 2.2.0: the ``data`` scope and user data in ``complete`` (#336)."""

from __future__ import annotations

import gzip
import io
import json
import hashlib
import tarfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import pytest
from psycopg.rows import dict_row

import tallybadger.core.config as core_config
from tallybadger.audit import AUDIT_COLUMNS, Actor, stamp_connection
from tallybadger.auth.service import AuthService, SignedInUser
from tallybadger.auth.api_keys import new_secret
from tallybadger.auth.permissions import ALL_PERMISSIONS, BUILT_IN_ROLES
from tallybadger.backup.errors import SnapshotValidationError
from tallybadger.backup.snapshot import export_snapshot, import_snapshot
from tallybadger.db import connect_database
from tallybadger.db_migrations import apply_sql_migrations
from tallybadger.ledger.models import JournalEntryWrite, JournalLineIn
from tallybadger.ledger.service import LedgerService
from tallybadger.main import app

from conftest import clear_users

pytestmark = pytest.mark.integration

PASSWORD = "correct horse battery staple"
LEDGER_TABLES = (
    "cheque_register_filter_presets, journal_entry_filter_presets, import_templates, "
    "settlement_allocations, accrual_obligations, journal_lines, journal_entry_review_messages, "
    "journal_entry_attachments, attachments, journal_entries, import_batches, cheques, "
    "accrual_plans, party_match_patterns, parties, cel_rule_sets, ledger_settings, accounts"
)
USER_DATA_MEMBERS = {
    "users.json", "user_password_history.json", "roles.json", "role_permissions.json",
    "api_keys.json", "security_settings.json",
}


def _connect(db_url: str):
    return connect_database(db_url, row_factory=dict_row)


def _wipe(db_url: str) -> None:
    clear_users(db_url)
    with _connect(db_url) as conn:
        conn.execute("DELETE FROM sessions")
        conn.execute(f"TRUNCATE TABLE {LEDGER_TABLES} RESTART IDENTITY CASCADE")
        conn.execute("INSERT INTO ledger_settings (id) VALUES (1)")
        conn.execute("DELETE FROM security_settings")
        conn.execute("INSERT INTO security_settings (id) VALUES (1)")


@pytest.fixture(scope="module", autouse=True)
def migrated(integration_db_url: str) -> None:
    apply_sql_migrations(integration_db_url)


@pytest.fixture(autouse=True)
def clean(integration_db_url: str) -> Iterator[None]:
    _wipe(integration_db_url)
    yield
    _wipe(integration_db_url)


@pytest.fixture
def auth(integration_db_url: str) -> AuthService:
    return AuthService(lambda: _connect(integration_db_url)).acting_as(Actor("owner", "laptop"))


@pytest.fixture
def system_key(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    secret = new_secret().secret
    monkeypatch.setenv("TALLYBADGER_SERVICE_API_KEY", secret)
    core_config.get_settings.cache_clear()
    yield secret
    core_config.get_settings.cache_clear()


def _seed_user_data(auth: AuthService, db_url: str) -> None:
    """alice (custom Role ``Clerk``) with an API key and a session; bob (built-in Bookkeeper)."""
    role = auth.create_role("Clerk", ["accounts:read", "journal-entries:read"])
    auth.create_user("alice", PASSWORD, role_id=role["id"])
    bookkeeper = next(r for r in auth.list_roles() if r["name"] == "Bookkeeper")
    auth.create_user("bob", PASSWORD, role_id=bookkeeper["id"])
    alice = SignedInUser(auth.get_user_id("alice"), "alice", False, permissions=frozenset(ALL_PERMISSIONS))
    auth.create_api_key(alice, "phone", ["accounts:read"])
    auth.update_security_settings(password_min_length=14)
    auth.login("alice", PASSWORD, ip="10.0.0.1", user_agent="pytest")
    with _connect(db_url) as conn:
        conn.execute("INSERT INTO accounts (name, type) VALUES ('Cash', 'asset')")


def _post_entry_as_carol(db_url: str) -> None:
    @contextmanager
    def as_carol():
        with _connect(db_url) as conn:
            stamp_connection(conn, Actor("carol", "phone"))
            yield conn

    with _connect(db_url) as conn:
        cash = conn.execute("SELECT id FROM accounts WHERE name = 'Cash'").fetchone()["id"]
        rent = conn.execute(
            "INSERT INTO accounts (name, type) VALUES ('Rent', 'revenue') RETURNING id").fetchone()["id"]
    LedgerService(connection_factory=as_carol).create_entry(JournalEntryWrite(
        entry_date=date(2026, 1, 2), summary="Audited", description="Audited",
        lines=[JournalLineIn(account_id=cash, amount=Decimal("5.00")),
               JournalLineIn(account_id=rent, amount=Decimal("-5.00"))],
    ))


def _members(archive: bytes) -> dict[str, bytes]:
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(archive)), mode="r:") as tar:
        return {m.name: tar.extractfile(m).read() for m in tar if m.isfile()}


def _rows(archive: bytes, member: str) -> list[dict]:
    return json.loads(_members(archive)[member])["rows"]


def _user_data_state(db_url: str) -> dict:
    audit = ", ".join(AUDIT_COLUMNS)
    with _connect(db_url) as conn:
        return {
            "users": conn.execute(
                f"SELECT id, username, password_hash, role_id, is_active, {audit} FROM users "
                "WHERE username <> 'system' ORDER BY id").fetchall(),
            "roles": conn.execute(
                f"SELECT id, name, {audit} FROM roles WHERE NOT is_builtin ORDER BY id").fetchall(),
            "role_permissions": conn.execute(
                "SELECT role_id, permission FROM role_permissions rp JOIN roles r ON r.id = rp.role_id "
                "WHERE NOT r.is_builtin ORDER BY 1, 2").fetchall(),
            "api_keys": conn.execute(
                f"SELECT id, key_id, user_id, name, secret_hash, permissions, {audit} FROM api_keys "
                "WHERE NOT is_system ORDER BY id").fetchall(),
            "history": conn.execute(
                "SELECT id, user_id, password_hash FROM user_password_history ORDER BY id").fetchall(),
            "security_settings": conn.execute(
                f"SELECT password_min_length, {audit} FROM security_settings").fetchall(),
        }


def _accounts(db_url: str) -> list[dict]:
    audit = ", ".join(AUDIT_COLUMNS)
    with _connect(db_url) as conn:
        return conn.execute(f"SELECT id, name, {audit} FROM accounts ORDER BY id").fetchall()


def _export(db_url: str, export_type: str) -> bytes:
    with _connect(db_url) as conn:
        return export_snapshot(conn, export_type)


def _import(db_url: str, archive: bytes, **kwargs):
    with _connect(db_url) as conn:
        return import_snapshot(conn, archive, **kwargs)


def test_data_export_has_configuration_and_financial_members_but_no_user_data(
    integration_db_url: str, auth: AuthService,
) -> None:
    _seed_user_data(auth, integration_db_url)

    data = _members(_export(integration_db_url, "data"))
    complete = _members(_export(integration_db_url, "complete"))

    assert "accounts.json" in data and "journal_entries.json" in data
    assert not USER_DATA_MEMBERS & set(data)
    assert set(complete) == set(data) | USER_DATA_MEMBERS
    assert json.loads(data["metadata.json"])["format_version"] == "2.4.0"


def test_complete_export_excludes_system_user_built_in_roles_system_keys_and_sessions(
    integration_db_url: str, auth: AuthService, system_key: str,
) -> None:
    _seed_user_data(auth, integration_db_url)
    auth.ensure_system_key(system_key)

    archive = _export(integration_db_url, "complete")

    assert [r["username"] for r in _rows(archive, "users.json")] == ["alice", "bob"]
    assert [r["name"] for r in _rows(archive, "roles.json")] == ["Clerk"]
    assert {r["permission"] for r in _rows(archive, "role_permissions.json")} == {
        "accounts:read", "journal-entries:read"}
    assert [r["name"] for r in _rows(archive, "api_keys.json")] == ["phone"]
    assert len(_rows(archive, "security_settings.json")) == 1
    assert not any(name.startswith("sessions") for name in _members(archive))


@pytest.mark.parametrize("export_type", ["configuration", "financial", "data", "complete"])
def test_round_trip_preserves_audit_fields(
    integration_db_url: str, auth: AuthService, export_type: str,
) -> None:
    _seed_user_data(auth, integration_db_url)
    _post_entry_as_carol(integration_db_url)
    accounts_before = _accounts(integration_db_url)
    users_before = _user_data_state(integration_db_url)
    with _connect(integration_db_url) as conn:
        entries_before = conn.execute(
            f"SELECT id, {', '.join(AUDIT_COLUMNS)} FROM journal_entries").fetchall()
    archive = _export(integration_db_url, export_type)

    if export_type == "financial":
        with _connect(integration_db_url) as conn:
            conn.execute("TRUNCATE journal_entries CASCADE")
        _import(integration_db_url, archive)
    else:
        _wipe(integration_db_url)
        _import(integration_db_url, archive, restore_mode="erase-reload")

    with _connect(integration_db_url) as conn:
        entries_after = conn.execute(
            f"SELECT id, {', '.join(AUDIT_COLUMNS)} FROM journal_entries").fetchall()
    if export_type != "configuration":
        assert entries_after == entries_before
        assert entries_after[0]["created_by"] == "carol"
    if export_type != "financial":
        assert _accounts(integration_db_url) == accounts_before
    if export_type == "complete":
        assert _user_data_state(integration_db_url) == users_before
        assert users_before["users"][0]["created_by"] == "owner"
        assert users_before["users"][0]["created_via"] == "laptop"


def _repack(archive: bytes, *, metadata: dict | None = None, **members: bytes) -> bytes:
    """Rewrite ``archive`` with replaced members (manifest digests recomputed), metadata last."""
    original = _members(archive)
    meta = metadata or json.loads(original["metadata.json"])
    bodies = {name: members.get(name.replace(".", "_"), body) for name, body in original.items()}
    for name, body in bodies.items():
        if name.endswith(".json") and name != "metadata.json":
            envelope = json.loads(body)
            if envelope.get("format_version") != meta["format_version"]:
                envelope["format_version"] = meta["format_version"]
                bodies[name] = json.dumps(envelope).encode()
    for item in meta["member_manifest"]:
        item["sha256"] = hashlib.sha256(bodies[item["path"]]).hexdigest()
    bodies["metadata.json"] = json.dumps(meta).encode()
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name in [i["path"] for i in meta["member_manifest"]] + ["metadata.json"]:
            info = tarfile.TarInfo(name)
            info.size = len(bodies[name])
            tar.addfile(info, io.BytesIO(bodies[name]))
    return out.getvalue()


def _with_rows(archive: bytes, member: str, rows: list[dict]) -> bytes:
    envelope = json.loads(_members(archive)[member])
    envelope["rows"] = rows
    return _repack(archive, **{member.replace(".", "_"): json.dumps(envelope).encode()})


def test_built_in_roles_restore_by_name_when_ids_differ(integration_db_url: str, auth: AuthService) -> None:
    _seed_user_data(auth, integration_db_url)
    archive = _export(integration_db_url, "complete")
    users = _rows(archive, "users.json")
    bob = next(u for u in users if u["username"] == "bob")
    assert bob["role"] == "Bookkeeper"
    bob["role_id"] = 9999  # the source Instance's Bookkeeper id
    archive = _with_rows(archive, "users.json", users)

    _import(integration_db_url, archive, restore_mode="erase-reload")

    with _connect(integration_db_url) as conn:
        role = conn.execute(
            "SELECT r.name FROM users u JOIN roles r ON r.id = u.role_id WHERE u.username = 'bob'"
        ).fetchone()
    assert role["name"] == "Bookkeeper"


def test_a_legacy_users_row_without_a_role_name_maps_seed_ids_by_name(
    integration_db_url: str, auth: AuthService,
) -> None:
    _seed_user_data(auth, integration_db_url)
    archive = _export(integration_db_url, "complete")
    users = _rows(archive, "users.json")
    for user in users:
        user.pop("role")
    bob = next(u for u in users if u["username"] == "bob")
    bob["role_id"] = 2  # migration 038 seeded Bookkeeper second
    archive = _with_rows(archive, "users.json", users)

    _import(integration_db_url, archive, restore_mode="erase-reload")

    with _connect(integration_db_url) as conn:
        role = conn.execute(
            "SELECT r.name FROM users u JOIN roles r ON r.id = u.role_id WHERE u.username = 'bob'"
        ).fetchone()
    assert role["name"] == "Bookkeeper"


def _change_target_user_data(auth: AuthService) -> None:
    auth.create_user("dave", PASSWORD)
    auth.update_security_settings(password_min_length=20)


@pytest.mark.parametrize("restore_mode", ["abort", "overwrite", "erase-reload"])
def test_skip_user_data_loads_data_and_leaves_target_user_data_untouched(
    integration_db_url: str, auth: AuthService, restore_mode: str,
) -> None:
    _seed_user_data(auth, integration_db_url)
    accounts_before = _accounts(integration_db_url)
    archive = _export(integration_db_url, "complete")
    _wipe(integration_db_url)
    _change_target_user_data(auth)
    auth.login("dave", PASSWORD, ip="10.0.0.2", user_agent="pytest")
    target = _user_data_state(integration_db_url)
    if restore_mode == "abort":
        with _connect(integration_db_url) as conn:
            conn.execute("DELETE FROM ledger_settings")

    _import(integration_db_url, archive, restore_mode=restore_mode, skip_user_data=True)

    assert _accounts(integration_db_url) == accounts_before
    assert _user_data_state(integration_db_url) == target
    with _connect(integration_db_url) as conn:
        assert conn.execute("SELECT count(*) AS n FROM sessions").fetchone()["n"] == 1


def test_skip_user_data_still_verifies_user_data_members_against_the_manifest(
    integration_db_url: str, auth: AuthService,
) -> None:
    from tallybadger.backup.errors import SnapshotIntegrityError

    _seed_user_data(auth, integration_db_url)
    archive = _export(integration_db_url, "complete")
    meta = json.loads(_members(archive)["metadata.json"])
    tampered = _members(archive)["users.json"].replace(b"alice", b"mallory")
    bodies = {**_members(archive), "users.json": tampered}
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name in [i["path"] for i in meta["member_manifest"]] + ["metadata.json"]:
            info = tarfile.TarInfo(name)
            info.size = len(bodies[name])
            tar.addfile(info, io.BytesIO(bodies[name]))
    _wipe(integration_db_url)

    with pytest.raises(SnapshotIntegrityError):
        _import(integration_db_url, out.getvalue(), restore_mode="erase-reload", skip_user_data=True)


@pytest.mark.parametrize("export_type", ["configuration", "data"])
def test_skip_user_data_is_only_valid_for_complete(
    integration_db_url: str, export_type: str,
) -> None:
    archive = _export(integration_db_url, export_type)

    with pytest.raises(SnapshotValidationError, match="skip_user_data"):
        _import(integration_db_url, archive, restore_mode="erase-reload", skip_user_data=True)


def test_legacy_complete_archive_imports_as_data_with_system_audit_defaults(
    integration_db_url: str, auth: AuthService,
) -> None:
    _seed_user_data(auth, integration_db_url)
    data = _export(integration_db_url, "data")
    meta = json.loads(_members(data)["metadata.json"])
    meta.update(format_version="2.1.0", export_type="complete")
    meta["member_manifest"] = [i for i in meta["member_manifest"] if not i["path"].startswith(("captures", "loan"))]
    legacy = _repack(data, metadata=meta)
    legacy = _with_rows(legacy, "accounts.json", [
        {k: v for k, v in row.items() if k not in AUDIT_COLUMNS}
        for row in _rows(legacy, "accounts.json")
    ])
    _wipe(integration_db_url)
    _change_target_user_data(auth)
    target = _user_data_state(integration_db_url)

    result = _import(integration_db_url, legacy, restore_mode="erase-reload")

    assert result.format_deprecation_warning is not None
    assert _user_data_state(integration_db_url) == target
    accounts = _accounts(integration_db_url)
    assert [a["name"] for a in accounts] == ["Cash"]
    assert {(a["created_by"], a["updated_by"]) for a in accounts} == {("system", "system")}


def test_user_data_restore_ends_sessions_and_re_ensures_system_user_roles_and_key(
    integration_db_url: str, auth: AuthService, system_key: str,
) -> None:
    _seed_user_data(auth, integration_db_url)
    archive = _export(integration_db_url, "complete")
    with _connect(integration_db_url) as conn:
        conn.execute("UPDATE api_keys SET revoked_at = now() WHERE is_system")
        conn.execute("DELETE FROM roles WHERE name = 'Viewer'")

    _import(integration_db_url, archive, restore_mode="overwrite")

    with _connect(integration_db_url) as conn:
        assert conn.execute("SELECT count(*) AS n FROM sessions").fetchone()["n"] == 0
        assert conn.execute("SELECT 1 FROM users WHERE username = 'system'").fetchone()
        roles = {
            row["name"]: set(row["permissions"])
            for row in conn.execute(
                "SELECT r.name, array_agg(rp.permission) AS permissions FROM roles r "
                "JOIN role_permissions rp ON rp.role_id = r.id WHERE r.is_builtin GROUP BY r.name"
            ).fetchall()
        }
        live_keys = conn.execute(
            "SELECT key_id FROM api_keys WHERE is_system AND revoked_at IS NULL").fetchall()
    assert roles == {name: set(perms) for name, perms in BUILT_IN_ROLES.items()}
    assert [k["key_id"] for k in live_keys] == [system_key.split("_")[1]]


def test_api_import_drops_unknown_role_permissions_with_a_warning(
    http_client, integration_db_url: str, auth: AuthService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TALLYBADGER_DATABASE_URL", integration_db_url)
    core_config.get_settings.cache_clear()
    _seed_user_data(auth, integration_db_url)
    archive = _export(integration_db_url, "complete")
    clerk_id = _rows(archive, "roles.json")[0]["id"]
    archive = _with_rows(archive, "role_permissions.json", [
        *_rows(archive, "role_permissions.json"), {"role_id": clerk_id, "permission": "ghosts:haunt"},
    ])
    _wipe(integration_db_url)

    response = http_client.post(
        "/backup/import?restore_mode=erase-reload", content=archive,
        headers={"Content-Type": "application/gzip"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["warnings"] == ["Dropped unknown permission 'ghosts:haunt' from Role 'Clerk'."]
    with _connect(integration_db_url) as conn:
        perms = conn.execute(
            "SELECT permission FROM role_permissions WHERE role_id = %s ORDER BY 1", (clerk_id,)).fetchall()
    assert [p["permission"] for p in perms] == ["accounts:read", "journal-entries:read"]
    core_config.get_settings.cache_clear()


def test_api_skip_user_data_query_parameter(
    http_client, integration_db_url: str, auth: AuthService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TALLYBADGER_DATABASE_URL", integration_db_url)
    core_config.get_settings.cache_clear()
    _seed_user_data(auth, integration_db_url)
    complete = _export(integration_db_url, "complete")
    data = http_client.post("/backup/export?export_type=data")
    assert data.status_code == 200
    assert 'filename="tallybadger-data-' in data.headers["content-disposition"]
    _wipe(integration_db_url)

    def post(archive: bytes, skip: str):
        return http_client.post(
            f"/backup/import?restore_mode=erase-reload&skip_user_data={skip}", content=archive,
            headers={"Content-Type": "application/gzip"},
        )

    assert post(data.content, "true").status_code == 400
    assert post(complete, "maybe").status_code == 400
    assert post(complete, "true").status_code == 200
    with _connect(integration_db_url) as conn:
        assert conn.execute("SELECT count(*) AS n FROM users WHERE username <> 'system'").fetchone()["n"] == 0
    assert post(complete, "false").status_code == 200
    with _connect(integration_db_url) as conn:
        assert conn.execute("SELECT count(*) AS n FROM users WHERE username <> 'system'").fetchone()["n"] == 2
    core_config.get_settings.cache_clear()
