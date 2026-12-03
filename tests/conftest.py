"""Pytest hooks shared across backend tests.

Patches :func:`psycopg.connect` at import time so test modules that bind ``connect``
via ``from psycopg import connect`` still receive timezone-aware connections.
"""

from __future__ import annotations

from collections.abc import Iterator
import os

import psycopg
import pytest
from fastapi.testclient import TestClient

from tallybadger.core.timezone import configure_connection_timezone
from tallybadger.auth.access import backup_export, signed_in, signed_in_password_due
from tallybadger.auth.service import SignedInUser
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

    It is signed in as ``SIGNED_IN_USER`` (every signed-in User can do everything
    until Roles arrive in #331): the signed-in Requirements are overridden, so no
    Session or CSRF check runs. ``tests/test_auth_integration.py`` tests real sign-in.

    Exceptions that build their own client:

    - ``tests/test_health.py::test_built_ui_and_api_share_an_origin`` builds a
      separate app with ``create_app(ui_dir=...)`` to test the deployed UI mount.
    """
    sign_in_as_test_user(app)
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


SIGNED_IN_USER = SignedInUser(user_id=0, username="tester", must_change_password=False)


def sign_in_as_test_user(target) -> None:
    """Make every request to ``target`` act as ``SIGNED_IN_USER``."""
    for requirement in (signed_in, signed_in_password_due, backup_export):
        target.dependency_overrides[requirement] = lambda: SIGNED_IN_USER


@pytest.fixture
def signed_in_app() -> Iterator[None]:
    """For tests that serve ``app`` over a real socket: requests act as ``SIGNED_IN_USER``.

    tbload and tbsave sign in with API keys once #333 ships them.
    """
    sign_in_as_test_user(app)
    yield
    app.dependency_overrides.clear()
