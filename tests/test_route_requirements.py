"""Every route declares exactly one access Requirement, and signed-in routes refuse anonymous requests (#327)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import Mount

from tallybadger.auth.access import (
    Requirement,
    backup_export,
    public,
    signed_in,
    signed_in_password_due,
)
from tallybadger.auth.service import get_auth_service
from tallybadger.main import create_app

try:  # FastAPI >= 0.165 resolves included routers lazily.
    from fastapi.routing import iter_route_contexts
except ImportError:  # pragma: no cover - older FastAPI lists routes flat
    iter_route_contexts = None

EXPECTED = {
    ("GET", "/health"): public,
    ("GET", "/"): public,
    ("POST", "/auth/login"): public,
    ("GET", "/auth/me"): signed_in_password_due,
    ("POST", "/auth/password"): signed_in_password_due,
    ("POST", "/auth/password-check"): signed_in_password_due,
    ("POST", "/auth/logout"): signed_in_password_due,
    ("POST", "/backup/export"): backup_export,
}
STATIC_MOUNTS = {"/assets"}


def _deployed_app(tmp_path: Path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html></html>")
    return create_app(ui_dir=tmp_path)


def _routes(app) -> list:
    """Registered routes with router-level dependencies applied: (original route, effective route)."""
    if iter_route_contexts is None:
        return [(route, route) for route in app.routes]
    return [(ctx.original_route, ctx) for ctx in iter_route_contexts(app.routes)]


def _requirements(route) -> list[Requirement]:
    return [d.call for d in route.dependant.dependencies if isinstance(d.call, Requirement)]


def _endpoints(app):
    return [
        (method, route)
        for original, route in _routes(app)
        if isinstance(original, APIRoute)
        for method in sorted(route.methods)
    ]


def test_every_route_declares_exactly_one_requirement(tmp_path: Path) -> None:
    app = _deployed_app(tmp_path)
    undeclared = []
    for method, route in _endpoints(app):
        requirements = _requirements(route)
        if len(requirements) != 1:
            undeclared.append(f"{method} {route.path}: {requirements}")
            continue
        expected = EXPECTED.get((method, route.path), signed_in)
        assert requirements[0] is expected, f"{method} {route.path}"
    assert undeclared == []
    others = [original for original, _ in _routes(app) if not isinstance(original, APIRoute)]
    assert others and all(isinstance(r, Mount) and r.path in STATIC_MOUNTS for r in others), others


class _NoSessions:
    def user_for_session(self, token: str):
        return None

    def users_exist(self) -> bool:
        return False


@pytest.fixture
def anonymous(tmp_path: Path) -> TestClient:
    app = _deployed_app(tmp_path)
    app.dependency_overrides[get_auth_service] = _NoSessions
    return TestClient(app, base_url="https://testserver")


def _signed_in_endpoints():
    app = create_app()
    return [
        (method, re.sub(r"\{[^}]+\}", "1", route.path))
        for method, route in _endpoints(app)
        if _requirements(route) != [public]
    ]


@pytest.mark.parametrize("method,path", _signed_in_endpoints())
def test_signed_in_routes_refuse_anonymous_requests(anonymous: TestClient, method: str, path: str) -> None:
    r = anonymous.request(method, path)
    assert r.status_code == 401, r.text
    assert r.json() == {"detail": "Sign in required.", "users_exist": False}


def test_static_ui_needs_no_sign_in(anonymous: TestClient) -> None:
    assert anonymous.get("/").status_code == 200
    assert anonymous.get("/health").status_code == 200
