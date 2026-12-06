"""Sample routes for each resource refuse a User whose Role lacks their Permission (#331).

The Requirement refuses before the handler runs, so no database is needed.
"""

from __future__ import annotations

import pytest

from tallybadger.auth.permissions import ALL_PERMISSIONS

ORIGIN = {"Origin": "http://testserver"}

SAMPLES = [
    ("GET", "/accounts", "accounts:read"),
    ("POST", "/accounts", "accounts:create"),
    ("PATCH", "/accounts/1", "accounts:update"),
    ("GET", "/parties/subtype-suggestions", "parties:read"),
    ("POST", "/parties", "parties:create"),
    ("PATCH", "/parties/1", "parties:update"),
    ("GET", "/journal-entries", "journal-entries:read"),
    ("POST", "/journal-entries/settlement-preview", "journal-entries:read"),
    ("POST", "/journal-entries", "journal-entries:create"),
    ("PUT", "/journal-entries/1", "journal-entries:update"),
    ("DELETE", "/journal-entries/1/review-messages/1", "journal-entries:update"),
    ("DELETE", "/journal-entries/1", "journal-entries:delete"),
    ("GET", "/journal-entries/1/attachments", "attachments:read"),
    ("POST", "/journal-entries/1/attachments", "attachments:create"),
    ("DELETE", "/journal-entries/1/attachments/1", "attachments:delete"),
    ("GET", "/accrual-plans", "accrual-plans:read"),
    ("POST", "/accrual-plans/preview", "accrual-plans:create"),
    ("PATCH", "/accrual-plans/1", "accrual-plans:update"),
    ("DELETE", "/accrual-plans/1", "accrual-plans:delete"),
    ("GET", "/obligations/1", "obligations:read"),
    ("PATCH", "/obligations/1/status", "obligations:update"),
    ("POST", "/settlements", "settlements:create"),
    ("GET", "/cheques/filter-options", "cheques:read"),
    ("POST", "/cheques/series/preview", "cheques:create"),
    ("PATCH", "/cheques/1", "cheques:update"),
    ("POST", "/imports/csv/execute", "imports:execute"),
    ("GET", "/import-batches", "import-batches:read"),
    ("DELETE", "/import-batches/1", "import-batches:delete"),
    ("GET", "/import-templates", "import-templates:read"),
    ("POST", "/import-templates", "import-templates:create"),
    ("PATCH", "/import-templates/1", "import-templates:update"),
    ("DELETE", "/import-templates/1", "import-templates:delete"),
    ("POST", "/import-rules/cel/evaluate", "cel-rule-sets:read"),
    ("POST", "/import-rules/cel/rule-sets", "cel-rule-sets:create"),
    ("PATCH", "/import-rules/cel/rule-sets/1", "cel-rule-sets:update"),
    ("DELETE", "/import-rules/cel/rule-sets/1", "cel-rule-sets:delete"),
    ("GET", "/journal-entry-filter-presets", "filter-presets:read"),
    ("POST", "/cheque-register-filter-presets", "filter-presets:create"),
    ("PUT", "/journal-entry-filter-presets/1", "filter-presets:update"),
    ("DELETE", "/cheque-register-filter-presets/1", "filter-presets:delete"),
    ("PATCH", "/ledger-settings", "ledger-settings:update"),
    ("GET", "/reports/balance-sheet/export", "reports:read"),
    ("POST", "/scanner/flatbed", "scanner:use"),
    ("POST", "/captures", "captures:create"),
    ("GET", "/captures/status?client_ids=x", "captures:create"),
    ("GET", "/loans", "loans:read"),
    ("GET", "/loans/1", "loans:read"),
    ("GET", "/loans/1/schedule", "loans:read"),
    ("POST", "/loans/preview", "loans:manage"),
    ("POST", "/loans", "loans:manage"),
    ("PATCH", "/loans/1", "loans:manage"),
    ("POST", "/loans/1/changes", "loans:manage"),
    ("DELETE", "/loans/1/changes/1", "loans:manage"),
    ("POST", "/backup/export", "backup:export"),
    ("POST", "/backup/import", "backup:import"),
    ("GET", "/users", "users:manage"),
    ("POST", "/users/bea/password", "users:manage"),
    ("GET", "/permissions", "roles:manage"),
    ("DELETE", "/roles/1", "roles:manage"),
    ("GET", "/security-settings", "security-settings:read"),
    ("PATCH", "/security-settings", "security-settings:update"),
]


def test_the_samples_cover_every_routed_resource() -> None:
    resources = {p.split(":")[0] for p in ALL_PERMISSIONS} - {"api-keys"}
    assert {p.split(":")[0] for _, _, p in SAMPLES} == resources


@pytest.mark.parametrize("method,path,permission", SAMPLES)
def test_a_route_refuses_a_role_without_its_permission(
    client_with_permissions, method: str, path: str, permission: str,
) -> None:
    c = client_with_permissions(*(p for p in ALL_PERMISSIONS if p != permission))
    r = c.request(method, path, headers=ORIGIN)
    assert (r.status_code, r.json()) == (403, {"detail": f"Missing permission {permission}."})


@pytest.mark.parametrize("path,create", [
    ("/journal-entries/1/attachments/scan", "attachments:create"),
    ("/accrual-plans/scan", "accrual-plans:create"),
])
def test_scan_endpoints_also_need_their_resources_create(client_with_permissions, path, create) -> None:
    r = client_with_permissions("scanner:use").post(path, headers=ORIGIN)
    assert (r.status_code, r.json()) == (403, {"detail": f"Missing permission {create}."})
    r = client_with_permissions(create).post(path, headers=ORIGIN)
    assert (r.status_code, r.json()) == (403, {"detail": "Missing permission scanner:use."})
    r = client_with_permissions().post(path, headers=ORIGIN)
    assert r.json() == {"detail": f"Missing permission {create}, scanner:use."}


def test_ledger_settings_read_needs_either_ledger_settings_or_accounts_read(client_with_permissions) -> None:
    c = client_with_permissions(*(p for p in ALL_PERMISSIONS if p not in ("ledger-settings:read", "accounts:read")))
    r = c.get("/ledger-settings")
    assert (r.status_code, r.json()) == (
        403, {"detail": "Missing permission ledger-settings:read or accounts:read."},
    )


def test_signed_in_only_routes_need_no_permission(client_with_permissions) -> None:
    assert client_with_permissions().get("/auth/me").json()["permissions"] == []
