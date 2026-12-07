"""Every route declares exactly one access Requirement (#327, #331), and signed-in routes refuse anonymous requests."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import Mount

from tallybadger.auth.access import Requirement, public, signed_in, signed_in_password_due
from tallybadger.auth.permissions import ALL_PERMISSIONS
from tallybadger.auth.service import get_auth_service
from tallybadger.main import create_app

try:  # FastAPI >= 0.165 resolves included routers lazily.
    from fastapi.routing import iter_route_contexts
except ImportError:  # pragma: no cover - older FastAPI lists routes flat
    iter_route_contexts = None

PUBLIC = {
    ("GET", "/health"), ("GET", "/"), ("POST", "/auth/login"),
    ("GET", "/companion-app/apk"), ("GET", "/companion-app/version"),
}
SIGNED_IN_ONLY = {("GET", "/date-range/resolve"), ("GET", "/openapi.json"), ("GET", "/docs")}
PASSWORD_DUE_ALLOWED = {
    ("GET", "/auth/me"), ("POST", "/auth/password"), ("POST", "/auth/password-check"),
    ("POST", "/auth/logout"),
}
# The spec's catalogue table (#322), route by route.
PERMISSIONS = {
    ("GET", "/accounts"): ("accounts:read",),
    ("GET", "/accounts/{account_id}/lines"): ("accounts:read",),
    ("POST", "/accounts"): ("accounts:create",),
    ("PATCH", "/accounts/{account_id}"): ("accounts:update",),
    ("GET", "/parties"): ("parties:read",),
    ("GET", "/parties/subtype-suggestions"): ("parties:read",),
    ("POST", "/parties"): ("parties:create",),
    ("PATCH", "/parties/{party_id}"): ("parties:update",),
    ("GET", "/journal-entries"): ("journal-entries:read",),
    ("GET", "/journal-entries/{entry_id}"): ("journal-entries:read",),
    ("POST", "/journal-entries/settlement-preview"): ("journal-entries:read",),
    ("POST", "/journal-entries"): ("journal-entries:create",),
    ("PUT", "/journal-entries/{entry_id}"): ("journal-entries:update",),
    ("DELETE", "/journal-entries/{entry_id}/review-messages/{message_id}"): ("journal-entries:update",),
    ("DELETE", "/journal-entries/{entry_id}"): ("journal-entries:delete",),
    ("GET", "/journal-entries/{entry_id}/attachments"): ("attachments:read",),
    ("GET", "/journal-entries/{entry_id}/attachments/{attachment_id}"): ("attachments:read",),
    ("POST", "/journal-entries/{entry_id}/attachments"): ("attachments:create",),
    ("POST", "/journal-entries/{entry_id}/attachments/scan"): ("attachments:create", "scanner:use"),
    ("DELETE", "/journal-entries/{entry_id}/attachments/{attachment_id}"): ("attachments:delete",),
    ("GET", "/accrual-plans"): ("accrual-plans:read",),
    ("GET", "/accrual-plans/{plan_id}"): ("accrual-plans:read",),
    ("POST", "/accrual-plans/preview"): ("accrual-plans:create",),
    ("POST", "/accrual-plans"): ("accrual-plans:create",),
    ("POST", "/accrual-plans/scan"): ("accrual-plans:create", "scanner:use"),
    ("PATCH", "/accrual-plans/{plan_id}"): ("accrual-plans:update",),
    ("DELETE", "/accrual-plans/{plan_id}"): ("accrual-plans:delete",),
    ("GET", "/obligations/{party_id}"): ("obligations:read",),
    ("PATCH", "/obligations/{obligation_id}/status"): ("obligations:update",),
    ("POST", "/settlements"): ("settlements:create",),
    ("GET", "/cheques"): ("cheques:read",),
    ("GET", "/cheques/filter-options"): ("cheques:read",),
    ("GET", "/cheques/{cheque_id}"): ("cheques:read",),
    ("POST", "/cheques"): ("cheques:create",),
    ("POST", "/cheques/series"): ("cheques:create",),
    ("POST", "/cheques/series/preview"): ("cheques:create",),
    ("PATCH", "/cheques/{cheque_id}"): ("cheques:update",),
    ("POST", "/imports/csv/execute"): ("imports:execute",),
    ("GET", "/import-batches"): ("import-batches:read",),
    ("DELETE", "/import-batches/{batch_id}"): ("import-batches:delete",),
    ("GET", "/import-templates"): ("import-templates:read",),
    ("GET", "/import-templates/{template_id}"): ("import-templates:read",),
    ("POST", "/import-templates"): ("import-templates:create",),
    ("PATCH", "/import-templates/{template_id}"): ("import-templates:update",),
    ("DELETE", "/import-templates/{template_id}"): ("import-templates:delete",),
    ("GET", "/import-rules/cel/rule-sets"): ("cel-rule-sets:read",),
    ("GET", "/import-rules/cel/rule-sets/{rule_set_id}"): ("cel-rule-sets:read",),
    ("POST", "/import-rules/cel/evaluate"): ("cel-rule-sets:read",),
    ("POST", "/import-rules/cel/rule-sets"): ("cel-rule-sets:create",),
    ("PATCH", "/import-rules/cel/rule-sets/{rule_set_id}"): ("cel-rule-sets:update",),
    ("DELETE", "/import-rules/cel/rule-sets/{rule_set_id}"): ("cel-rule-sets:delete",),
    **{
        (method, f"/{kind}-filter-presets{suffix}"): (f"filter-presets:{action}",)
        for kind in ("journal-entry", "cheque-register")
        for method, suffix, action in (
            ("GET", "", "read"), ("GET", "/{preset_id}", "read"), ("POST", "", "create"),
            ("PUT", "/{preset_id}", "update"), ("PATCH", "/{preset_id}", "update"),
            ("DELETE", "/{preset_id}", "delete"),
        )
    },
    ("GET", "/ledger-settings"): ("any of", "ledger-settings:read", "accounts:read"),
    ("PATCH", "/ledger-settings"): ("ledger-settings:update",),
    **{
        ("GET", f"/reports/{report}{suffix}"): ("reports:read",)
        for report in ("income-expense", "balance-sheet", "account-statement")
        for suffix in ("", "/export")
    },
    ("POST", "/scanner/flatbed"): ("scanner:use",),
    ("POST", "/captures"): ("captures:create",),
    ("GET", "/captures/status"): ("captures:create",),
    ("GET", "/captures"): ("captures:read",),
    ("GET", "/captures/{capture_id}"): ("captures:read",),
    ("GET", "/captures/{capture_id}/document"): ("captures:read",),
    ("PATCH", "/captures/{capture_id}"): ("captures:review",),
    ("POST", "/captures/{capture_id}/post"): ("captures:review",),
    ("POST", "/captures/{capture_id}/merge"): ("captures:review",),
    ("POST", "/captures/{capture_id}/discard"): ("captures:review",),
    ("GET", "/loans"): ("loans:read",),
    ("GET", "/loans/{loan_id}"): ("loans:read",),
    ("GET", "/loans/{loan_id}/schedule"): ("loans:read",),
    ("POST", "/loans/preview"): ("loans:manage",),
    ("POST", "/loans/standard-payment"): ("loans:manage",),
    ("POST", "/loans"): ("loans:manage",),
    ("PATCH", "/loans/{loan_id}"): ("loans:manage",),
    ("POST", "/loans/{loan_id}/changes"): ("loans:manage",),
    ("DELETE", "/loans/{loan_id}/changes/{change_id}"): ("loans:manage",),
    ("POST", "/loans/{loan_id}/interest-charges"): ("loans:manage",),
    ("POST", "/loans/{loan_id}/reconciliations"): ("loans:manage",),
    ("DELETE", "/loans/{loan_id}/reconciliations/{reconciliation_id}"): ("loans:manage",),
    ("POST", "/loans/{loan_id}/renew"): ("loans:manage",),
    ("POST", "/loans/{loan_id}/payout"): ("loans:manage",),
    ("POST", "/loans/{loan_id}/warnings/{key}/acknowledge"): ("loans:manage",),
    ("POST", "/backup/export"): ("backup:export",),
    ("POST", "/backup/import"): ("backup:import",),
    ("GET", "/users"): ("users:manage",),
    ("POST", "/users"): ("users:manage",),
    ("PATCH", "/users/{username}"): ("users:manage",),
    ("POST", "/users/{username}/password"): ("users:manage",),
    ("GET", "/permissions"): ("roles:manage",),
    ("GET", "/roles"): ("roles:manage",),
    ("POST", "/roles"): ("roles:manage",),
    ("PATCH", "/roles/{role_id}"): ("roles:manage",),
    ("DELETE", "/roles/{role_id}"): ("roles:manage",),
    ("GET", "/api-keys"): ("any of", "api-keys:create", "users:manage"),
    ("POST", "/api-keys"): ("api-keys:create",),
    ("DELETE", "/api-keys/{key_id}"): ("any of", "api-keys:create", "users:manage"),
    ("GET", "/security-settings"): ("security-settings:read",),
    ("PATCH", "/security-settings"): ("security-settings:update",),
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


def _declared(requirement: Requirement) -> object:
    if requirement is public:
        return "public"
    if requirement is signed_in_password_due:
        return "signed-in (password due allowed)"
    if requirement is signed_in:
        return "signed-in"
    if requirement.any_of:
        return ("any of", *requirement.permissions)
    return requirement.permissions


def _expected(method: str, path: str) -> object:
    if (method, path) in PUBLIC:
        return "public"
    if (method, path) in PASSWORD_DUE_ALLOWED:
        return "signed-in (password due allowed)"
    if (method, path) in SIGNED_IN_ONLY:
        return "signed-in"
    return PERMISSIONS.get((method, path), "undeclared in this test")


def test_every_route_declares_exactly_one_requirement(tmp_path: Path) -> None:
    app = _deployed_app(tmp_path)
    undeclared, mismatched = [], []
    for method, route in _endpoints(app):
        requirements = _requirements(route)
        if len(requirements) != 1:
            undeclared.append(f"{method} {route.path}: {requirements}")
            continue
        declared, expected = _declared(requirements[0]), _expected(method, route.path)
        if declared != expected:
            mismatched.append(f"{method} {route.path}: declares {declared}, expected {expected}")
    assert undeclared == []
    assert mismatched == []
    others = [original for original, _ in _routes(app) if not isinstance(original, APIRoute)]
    assert others and all(isinstance(r, Mount) and r.path in STATIC_MOUNTS for r in others), others


def test_every_expected_route_exists_and_names_catalogued_permissions(tmp_path: Path) -> None:
    registered = {(method, route.path) for method, route in _endpoints(_deployed_app(tmp_path))}
    assert set(PERMISSIONS) - registered == set()
    used = {p for permissions in PERMISSIONS.values() for p in permissions if p != "any of"}
    assert used - set(ALL_PERMISSIONS) == set()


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
