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

    Sign-in (#322) changes only this file: this fixture becomes a client signed in
    as a User with all Permissions, and factories for clients with a chosen set of
    Permissions or an API key go beside it.

    Exceptions that build their own client:

    - ``tests/test_health.py::test_built_ui_and_api_share_an_origin`` builds a
      separate app with ``create_app(ui_dir=...)`` to test the deployed UI mount.
    """
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()
