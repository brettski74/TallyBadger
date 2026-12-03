"""Pytest hooks shared across backend tests.

Patches :func:`psycopg.connect` at import time so test modules that bind ``connect``
via ``from psycopg import connect`` still receive timezone-aware connections.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from psycopg.rows import dict_row

from tallybadger.core.timezone import configure_connection_timezone
from tallybadger.auth.access import authenticate
from tallybadger.auth.permissions import ADMINISTRATOR, ALL_PERMISSIONS
from tallybadger.auth.service import AuthService, SignedInUser, get_auth_service
from tallybadger.db import connect_database
from tallybadger.main import app

_original_psycopg_connect = psycopg.connect


def _connect_with_timezone(conninfo: str = "", **kwargs):
    conn = _original_psycopg_connect(conninfo, **kwargs)
    configure_connection_timezone(conn)
    return conn


psycopg.connect = _connect_with_timezone  # type: ignore[assignment]


@pytest.fixture(scope="session")
def integration_db_url() -> str:
    db_url = os.environ.get("TALLYBADGER_TEST_DATABASE_URL")
    if not db_url:
        pytest.skip("TALLYBADGER_TEST_DATABASE_URL not set; skipping integration tests")
    return db_url


@pytest.fixture
def http_client() -> Iterator[TestClient]:
    """The one HTTP test client for the app; every test that calls the API uses it.

    Test modules point the app at the test database (or a stub) through
    ``app.dependency_overrides``, often in a module fixture (``api_client``,
    ``import_api_client``, ...) that requests this one. Overrides are cleared on
    teardown.

    It is signed in as ``SIGNED_IN_USER``, whose Role grants every Permission:
    ``authenticate`` is overridden, so no Session or CSRF check runs but every
    route's Requirement still does. ``client_with_permissions`` narrows the Role. ``tests/test_auth_integration.py`` tests real sign-in.

    Tests that need more than one client (a cookie jar per User), real sign-in,
    or another app from ``create_app()`` use ``new_client`` instead.

    Exceptions that build their own client:

    - ``tests/test_health.py::test_built_ui_and_api_share_an_origin`` builds a
      separate app with ``create_app(ui_dir=...)`` to test the deployed UI mount.
    """
    sign_in_as_test_user(app)
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture
def new_client() -> Iterator[Callable[..., TestClient]]:
    """``new_client(target=app, **kwargs)``: another HTTP test client, with its own cookie jar.

    Unlike ``http_client`` it signs nobody in: requests authenticate for real
    (Session cookie or Bearer API key) unless the test overrides ``authenticate``.
    ``base_url`` defaults to ``https://testserver`` so Secure cookies are sent;
    other keyword arguments (``headers``, ``cookies``, ``client``) go to ``TestClient``.
    Clients are closed on teardown.
    """
    clients: list[TestClient] = []

    def make(target=app, **kwargs) -> TestClient:
        kwargs.setdefault("base_url", "https://testserver")
        client = TestClient(target, **kwargs)
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.close()


SIGNED_IN_USER = SignedInUser(
    user_id=0, username="tester", must_change_password=False,
    role=ADMINISTRATOR, permissions=frozenset(ALL_PERMISSIONS),
)


def sign_in_as_test_user(target, permissions: frozenset[str] | None = None) -> None:
    """Make every request to ``target`` act as ``SIGNED_IN_USER``, or as a User whose Role grants only ``permissions``."""
    user = SIGNED_IN_USER
    if permissions is not None:
        user = SignedInUser(user_id=0, username="tester", must_change_password=False,
                            role="Tester", permissions=frozenset(permissions))
    target.dependency_overrides[authenticate] = lambda: user


@pytest.fixture
def client_with_permissions(http_client: TestClient):
    """``client_with_permissions(*names)``: the ``http_client``, signed in as a User whose Role grants only those Permissions."""

    def sign_in(*permissions: str) -> TestClient:
        sign_in_as_test_user(app, frozenset(permissions))
        return http_client

    return sign_in


@pytest.fixture
def signed_in_app() -> Iterator[None]:
    """For tests that serve ``app`` over a real socket: requests act as ``SIGNED_IN_USER``.

    tbload and tbsave tests that check ``--api-key`` use ``api_key_auth`` instead.
    """
    sign_in_as_test_user(app)
    yield
    app.dependency_overrides.clear()


KEY_TESTER = "keytester"
KEY_TESTER_PASSWORD = "correct horse battery staple"


def clear_users(db_url: str) -> None:
    """Remove every User but ``system``, their API keys, and every custom Role."""
    with _original_psycopg_connect(db_url) as conn:
        conn.execute("DELETE FROM api_keys WHERE NOT is_system")
        conn.execute("DELETE FROM users WHERE username <> 'system'")
        conn.execute("DELETE FROM roles WHERE NOT is_builtin")


@pytest.fixture
def api_key_auth(integration_db_url: str) -> Iterator[AuthService]:
    """The real AuthService on the test database, with no Users but ``system``; requests authenticate for real."""
    clear_users(integration_db_url)
    service = AuthService(lambda: connect_database(integration_db_url, row_factory=dict_row))
    app.dependency_overrides.pop(authenticate, None)
    app.dependency_overrides[get_auth_service] = lambda: service
    yield service
    app.dependency_overrides.pop(get_auth_service, None)
    clear_users(integration_db_url)


def create_key_tester(auth: AuthService, key_permissions, role_permissions, *, name: str = "test key") -> str:
    """A User ``keytester`` whose custom Role grants ``role_permissions``, and the secret of their API key with ``key_permissions``."""
    role = auth.create_role("Key tester", list(role_permissions))
    auth.create_user(KEY_TESTER, KEY_TESTER_PASSWORD, role_id=role["id"])
    owner = SignedInUser(auth.get_user_id(KEY_TESTER), KEY_TESTER, False,
                         permissions=frozenset(ALL_PERMISSIONS))
    return auth.create_api_key(owner, name, list(key_permissions))["secret"]


@pytest.fixture
def client_with_api_key(api_key_auth: AuthService, new_client) -> Callable[..., TestClient]:
    """``client_with_api_key(key_permissions, role_permissions)``: a client sending ``keytester``'s API key as Bearer."""

    def make(key_permissions, role_permissions) -> TestClient:
        secret = create_key_tester(api_key_auth, key_permissions, role_permissions)
        return new_client(headers={"Authorization": f"Bearer {secret}"})

    return make
