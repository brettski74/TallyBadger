"""User API keys (#333): create, list and revoke through HTTP, and the key × Role intersection per request."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from tallybadger.auth.api_keys import new_secret
from tallybadger.auth.service import AuthService
from conftest import KEY_TESTER

pytestmark = pytest.mark.integration

ORIGIN = {"Origin": "https://testserver"}
PASSWORD = "correct horse battery staple"


@pytest.fixture
def signed_in(api_key_auth: AuthService, new_client):
    """``signed_in(username, role="Administrator")``: a client signed in as a new User with that Role."""

    def sign_in(username: str, role: str = "Administrator") -> TestClient:
        role_id = next(r["id"] for r in api_key_auth.list_roles() if r["name"] == role)
        api_key_auth.create_user(username, PASSWORD, role_id=role_id)
        client = new_client(headers=ORIGIN)
        r = client.post("/auth/login", json={"username": username, "password": PASSWORD})
        assert r.status_code == 200, r.text
        return client

    return sign_in


def bearer(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


def create(client: TestClient, name: str, permissions: list[str], **extra) -> dict:
    r = client.post("/api-keys", json={"name": name, "permissions": permissions, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def test_created_secret_is_shown_once_and_works_as_bearer(api_key_auth: AuthService, signed_in, new_client) -> None:
    with signed_in("alice") as c:
        key = create(c, "phone", ["accounts:read", "journal-entries:create"])
        assert key["secret"].startswith("tb_")
        assert key["name"] == "phone" and key["username"] == "alice"
        assert key["permissions"] == ["accounts:read", "journal-entries:create"]
        listed = c.get("/api-keys").json()
    assert [k["name"] for k in listed] == ["phone"]
    assert "secret" not in listed[0] and listed[0]["last_used_at"] is None
    assert key["secret"] not in str(listed)

    with new_client() as program:
        assert program.get("/accounts", headers=bearer(key["secret"])).status_code == 200
        r = program.get("/cheques", headers=bearer(key["secret"]))
        assert r.status_code == 403 and r.json()["detail"] == "Missing permission cheques:read."
    with new_client() as program:
        listed = program.get("/api-keys", headers=bearer(key["secret"]))
    assert listed.status_code == 403  # the key lacks api-keys:create


def test_list_shows_dates_and_only_your_own_keys(api_key_auth: AuthService, signed_in, new_client) -> None:
    expiry = (datetime.now(timezone.utc) + timedelta(days=30)).replace(microsecond=0)
    with signed_in("alice") as alice, signed_in("bob") as bob:
        key = create(alice, "phone", ["accounts:read"], expires_at=expiry.isoformat())
        create(bob, "script", ["reports:read"])
        with new_client() as program:
            program.get("/accounts", headers=bearer(key["secret"]))
        mine = alice.get("/api-keys").json()
    assert [k["name"] for k in mine] == ["phone"]
    assert datetime.fromisoformat(mine[0]["expires_at"]) == expiry
    assert mine[0]["created_at"] and mine[0]["last_used_at"]
    assert mine[0]["is_system"] is False and mine[0]["revoked_at"] is None


def test_names_are_unique_per_user(api_key_auth: AuthService, signed_in) -> None:
    with signed_in("alice") as alice, signed_in("bob") as bob:
        create(alice, "phone", ["accounts:read"])
        r = alice.post("/api-keys", json={"name": " phone ", "permissions": ["accounts:read"]})
        assert r.status_code == 409 and r.json()["detail"] == "You already have an API key named 'phone'."
        create(bob, "phone", ["accounts:read"])


@pytest.mark.parametrize("body,detail", [
    ({"name": "", "permissions": ["accounts:read"]}, "API key name must be 1-100 characters (got 0)."),
    ({"name": "k", "permissions": []}, "API key 'k' needs at least one permission."),
    ({"name": "k", "permissions": ["accounts:fly"]}, "Unknown permission accounts:fly."),
    ({"name": "k", "permissions": ["accounts:read", "users:manage"]},
     "API key 'k' can't have permissions your Role lacks: users:manage."),
    ({"name": "k", "permissions": ["accounts:read"], "expires_at": "2020-01-01T00:00:00Z"},
     "API key k expiry 2020-01-01T00:00:00+00:00 is not in the future."),
])
def test_create_rejects_invalid_keys(api_key_auth: AuthService, body: dict, detail: str, signed_in) -> None:
    with signed_in("bea", role="Bookkeeper") as c:
        r = c.post("/api-keys", json=body)
        assert (r.status_code, r.json()["detail"]) == (422, detail)
        assert c.get("/api-keys").json() == []


def test_create_needs_api_keys_create(api_key_auth: AuthService, signed_in) -> None:
    with signed_in("vic", role="Viewer") as c:
        r = c.post("/api-keys", json={"name": "k", "permissions": ["accounts:read"]})
        assert r.status_code == 403 and r.json()["detail"] == "Missing permission api-keys:create."


def test_removing_a_role_permission_limits_the_key_at_once(
    api_key_auth: AuthService, client_with_api_key
) -> None:
    program = client_with_api_key(["accounts:read", "parties:read"], ["accounts:read", "parties:read"])
    assert program.get("/parties").status_code == 200
    role = next(r for r in api_key_auth.list_roles() if r["name"] == "Key tester")
    api_key_auth.update_role(role["id"], permissions=["accounts:read"])
    r = program.get("/parties")
    assert r.status_code == 403 and r.json()["detail"] == "Missing permission parties:read."
    assert program.get("/accounts").status_code == 200


def test_a_key_never_exceeds_its_role(client_with_api_key) -> None:
    program = client_with_api_key(["accounts:read", "parties:read"], ["accounts:read"])
    assert program.get("/accounts").status_code == 200
    assert program.get("/parties").status_code == 403


def test_disabling_the_user_blocks_their_keys_at_once(api_key_auth: AuthService, client_with_api_key) -> None:
    program = client_with_api_key(["accounts:read"], ["accounts:read"])
    assert program.get("/accounts").status_code == 200
    api_key_auth.set_active(KEY_TESTER, False)
    assert program.get("/accounts").status_code == 401
    api_key_auth.set_active(KEY_TESTER, True)
    assert program.get("/accounts").status_code == 200


def test_owner_revokes_own_key_and_the_row_stays(api_key_auth: AuthService, signed_in, new_client) -> None:
    with signed_in("alice") as c:
        key = create(c, "phone", ["accounts:read"])
        assert c.delete(f"/api-keys/{key['id']}").status_code == 204
        listed = c.get("/api-keys").json()
        assert c.delete(f"/api-keys/{key['id']}").status_code == 204
    assert [k["name"] for k in listed] == ["phone"] and listed[0]["revoked_at"]
    with new_client() as program:
        assert program.get("/accounts", headers=bearer(key["secret"])).status_code == 401
    with signed_in("carl") as c:
        create(c, "phone", ["accounts:read"])  # a revoked name is free again for its owner


def test_revoking_someone_elses_key_needs_users_manage(api_key_auth: AuthService, signed_in) -> None:
    with signed_in("admin") as admin, signed_in("bea", "Bookkeeper") as bea, \
            signed_in("bill", "Bookkeeper") as bill:
        key = create(bea, "phone", ["accounts:read"])
        r = bill.delete(f"/api-keys/{key['id']}")
        assert r.status_code == 403 and r.json()["detail"] == "Missing permission users:manage."
        assert bill.get("/api-keys?all=true").status_code == 403
        everyone = admin.get("/api-keys?all=true").json()
        assert [(k["username"], k["name"]) for k in everyone if not k["is_system"]] == [("bea", "phone")]
        assert admin.delete(f"/api-keys/{key['id']}").status_code == 204
        assert bea.get("/api-keys").json()[0]["revoked_at"]
        assert admin.delete("/api-keys/999999").status_code == 404


def test_nobody_can_revoke_the_system_key(api_key_auth: AuthService, signed_in, new_client) -> None:
    system = new_secret()
    api_key_auth.ensure_system_key(system.secret)
    with signed_in("admin") as admin:
        listed = admin.get("/api-keys?all=true").json()
        sys_key = next(k for k in listed if k["is_system"])
        assert sys_key["username"] == "system" and sys_key["name"] == "System API key"
        r = admin.delete(f"/api-keys/{sys_key['id']}")
    assert r.status_code == 409
    assert r.json()["detail"] == "The System API key can't be revoked; replace it with tbad rotate-service-key."
    with new_client() as program:
        assert program.post("/backup/export?export_type=configuration",
                            headers=bearer(system.secret)).status_code == 200


def test_a_key_never_creates_or_reads_a_session(client_with_api_key, new_client) -> None:
    program = client_with_api_key(["accounts:read"], ["accounts:read"])
    secret = program.headers["authorization"].split(" ", 1)[1]
    r = program.post("/auth/login", json={"username": KEY_TESTER, "password": secret})
    assert r.status_code == 401 and "set-cookie" not in r.headers
    with new_client(cookies={"tallybadger_session": secret}) as c:
        assert c.get("/accounts").status_code == 401


def test_a_throttled_username_still_works_with_its_api_key(client_with_api_key, new_client) -> None:
    program = client_with_api_key(["accounts:read"], ["accounts:read"])
    with new_client() as browser:
        statuses = [browser.post("/auth/login", json={"username": KEY_TESTER, "password": "wrong"}).status_code
                    for _ in range(7)]
    assert 429 in statuses
    for _ in range(3):
        assert program.get("/accounts").status_code == 200


def test_key_create_and_revoke_are_logged(api_key_auth: AuthService, caplog: pytest.LogCaptureFixture, signed_in) -> None:
    caplog.set_level("INFO", logger="tallybadger.auth")
    with signed_in("admin") as c:
        key = create(c, "phone", ["accounts:read"])
        c.delete(f"/api-keys/{key['id']}")
    assert "Created API key phone for User admin with accounts:read" in caplog.text
    assert "Revoked API key phone of User admin (by admin)" in caplog.text
    assert key["secret"] not in caplog.text


def test_users_manage_alone_sees_and_revokes_everyones_keys(api_key_auth: AuthService, signed_in) -> None:
    api_key_auth.create_role("Key auditor", ["users:manage"])
    with signed_in("bea", "Bookkeeper") as bea, signed_in("aud", "Key auditor") as auditor:
        key = create(bea, "phone", ["accounts:read"])
        everyone = auditor.get("/api-keys?all=true")
        assert everyone.status_code == 200, everyone.text
        assert [k["name"] for k in everyone.json() if not k["is_system"]] == ["phone"]
        assert auditor.delete(f"/api-keys/{key['id']}").status_code == 204
        r = auditor.post("/api-keys", json={"name": "mine", "permissions": ["users:manage"]})
        assert r.status_code == 403 and r.json()["detail"] == "Missing permission api-keys:create."
        r = auditor.get("/api-keys")
        assert r.status_code == 403 and r.json()["detail"] == "Missing permission api-keys:create."


def test_neither_permission_is_refused_on_api_keys(api_key_auth: AuthService, signed_in) -> None:
    with signed_in("val", "Viewer") as viewer:
        r = viewer.get("/api-keys?all=true")
        assert r.status_code == 403
        assert r.json()["detail"] == "Missing permission api-keys:create or users:manage."


def test_a_password_due_users_keys_are_refused_until_the_password_changes(
    api_key_auth: AuthService, client_with_api_key,
) -> None:
    with client_with_api_key(["accounts:read"], ["accounts:read", "api-keys:create"]) as c:
        assert c.get("/accounts").status_code == 200
        api_key_auth.reset_password(KEY_TESTER)
        r = c.get("/accounts")
        assert r.status_code == 403
        assert r.json()["detail"] == "Password change required: choose a new password before continuing."
        api_key_auth.set_password(KEY_TESTER, "brand new horse battery staple")
        assert c.get("/accounts").status_code == 200


def test_created_key_reports_the_public_key_hash_for_pairing(
    signed_in, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from tallybadger import tls
    from tallybadger.core.config import get_settings

    cert_pem, _ = tls.generate_self_signed(["books.lan"])
    (tmp_path / "cert.pem").write_bytes(cert_pem)
    monkeypatch.setenv("TALLYBADGER_TLS_DIR", str(tmp_path))
    get_settings.cache_clear()
    try:
        with signed_in("alice") as c:
            key = create(c, "phone", ["captures:create"])
            listed = c.get("/api-keys").json()
    finally:
        get_settings.cache_clear()
    import hashlib

    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    spki = x509.load_pem_x509_certificate(cert_pem).public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    assert key["public_key_sha256"] == hashlib.sha256(spki).hexdigest()
    assert "certificate_sha256" not in key
    assert all("public_key_sha256" not in k and "secret" not in k for k in listed)


def test_created_key_has_no_public_key_hash_when_the_app_holds_no_certificate(
    signed_in, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from tallybadger.core.config import get_settings

    monkeypatch.setenv("TALLYBADGER_TLS_DIR", str(tmp_path))
    get_settings.cache_clear()
    try:
        with signed_in("alice") as c:
            key = create(c, "phone", ["captures:create"])
    finally:
        get_settings.cache_clear()
    assert key["public_key_sha256"] is None
