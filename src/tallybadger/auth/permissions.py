"""The Permission catalogue and the built-in Roles (#331).

A Permission is ``<resource>:<action>``. The catalogue is fixed in code and
exposed read-only at ``GET /permissions``; migration ``038_roles_and_permissions``
seeds the built-in Roles from the same lists.
"""

from __future__ import annotations

CATALOGUE: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("accounts", ("read", "create", "update")),
    ("parties", ("read", "create", "update")),
    ("journal-entries", ("read", "create", "update", "delete")),
    ("attachments", ("read", "create", "delete")),
    ("accrual-plans", ("read", "create", "update", "delete")),
    ("obligations", ("read", "update")),
    ("settlements", ("create",)),
    ("cheques", ("read", "create", "update")),
    ("imports", ("execute",)),
    ("import-batches", ("read", "delete")),
    ("import-templates", ("read", "create", "update", "delete")),
    ("cel-rule-sets", ("read", "create", "update", "delete")),
    ("filter-presets", ("read", "create", "update", "delete")),
    ("ledger-settings", ("read", "update")),
    ("reports", ("read",)),
    ("scanner", ("use",)),
    ("captures", ("create", "read", "review")),
    ("loans", ("read", "manage")),
    ("backup", ("export", "import")),
    ("users", ("manage",)),
    ("roles", ("manage",)),
    ("api-keys", ("create",)),
    ("security-settings", ("read", "update")),
)

ALL_PERMISSIONS: tuple[str, ...] = tuple(
    f"{resource}:{action}" for resource, actions in CATALOGUE for action in actions
)

ADMINISTRATOR = "Administrator"
BOOKKEEPER = "Bookkeeper"
VIEWER = "Viewer"
SYSTEM_ROLE = "System"

_NOT_FOR_BOOKKEEPERS = frozenset(
    {"users:manage", "roles:manage", "security-settings:update", "backup:import"}
)

BUILT_IN_ROLES: dict[str, frozenset[str]] = {
    ADMINISTRATOR: frozenset(ALL_PERMISSIONS),
    BOOKKEEPER: frozenset(p for p in ALL_PERMISSIONS if p not in _NOT_FOR_BOOKKEEPERS),
    VIEWER: frozenset(p for p in ALL_PERMISSIONS if p.endswith(":read")),
    SYSTEM_ROLE: frozenset({"backup:export"}),
}


def catalogue() -> list[dict[str, str]]:
    """``GET /permissions``: every Permission in catalogue order."""
    return [
        {"name": f"{resource}:{action}", "resource": resource, "action": action}
        for resource, actions in CATALOGUE
        for action in actions
    ]


class UnknownPermissionError(ValueError):
    """A name that is not in the catalogue."""


def check_permissions(names: list[str]) -> list[str]:
    """Catalogue-ordered, de-duplicated names; raises for any unknown name."""
    unknown = sorted(set(names) - set(ALL_PERMISSIONS))
    if unknown:
        raise UnknownPermissionError(f"Unknown permission {', '.join(unknown)}.")
    wanted = set(names)
    return [p for p in ALL_PERMISSIONS if p in wanted]
