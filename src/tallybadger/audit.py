"""Audit attribution (#335, ADR-0003): who created and last updated a record, and through which API key.

Database triggers (``sql/039_audit_attribution.sql``) stamp the six audit columns from the
connection's ``tallybadger.audit_user`` / ``tallybadger.audit_via`` settings. The HTTP layer
builds an :class:`Actor` from the request's identity once and binds it to a domain service
with ``service.acting_as(actor)``; services never read HTTP state. A connection that names no
Actor (backend processes, migrations) is the System user.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import Any, Self, TypeVar

from pydantic import BaseModel

SYSTEM_USERNAME = "system"

AUDIT_COLUMNS = ("created_by", "created_via", "created_at", "updated_by", "updated_via", "updated_at")


def audit_columns_sql(alias: str = "") -> str:
    """The six audit columns for a SELECT list, qualified by ``alias`` when given."""
    prefix = f"{alias}." if alias else ""
    return ", ".join(f"{prefix}{c}" for c in AUDIT_COLUMNS)


@dataclass(frozen=True)
class Actor:
    """Who a change is attributed to: a User's username, and the API key name when one was used."""

    username: str
    via: str | None = None


SYSTEM_ACTOR = Actor(SYSTEM_USERNAME)


def stamp_connection(conn: Any, actor: Actor) -> None:
    """Name ``actor`` on ``conn`` for the audit triggers, for the rest of the connection's life."""
    conn.execute(
        "SELECT set_config('tallybadger.audit_user', %s, false), "
        "set_config('tallybadger.audit_via', %s, false)",
        (actor.username, actor.via or ""),
    )
    conn.commit()


def acting_connections(
    connection_factory: Callable[[], AbstractContextManager], actor: Actor,
) -> Callable[[], AbstractContextManager]:
    """A connection factory like ``connection_factory`` whose connections act as ``actor``."""

    @contextmanager
    def connect() -> Iterator[Any]:
        with connection_factory() as conn:
            stamp_connection(conn, actor)
            yield conn

    return connect


S = TypeVar("S")


def acting_as(service: S, actor: Actor, attribute: str = "_connection_factory") -> S:
    """A copy of ``service`` whose connections (``service.<attribute>``) act as ``actor``."""
    bound = copy.copy(service)
    setattr(bound, attribute, acting_connections(getattr(service, attribute), actor))
    return bound


class ActsAs:
    """Mixin for services: ``acting_as(actor)`` is a copy whose writes are attributed to ``actor``.

    The service keeps its connection factory in ``_connection_attribute`` (``_connection_factory``).
    """

    _connection_attribute = "_connection_factory"

    def acting_as(self, actor: Actor) -> Self:
        return acting_as(self, actor, self._connection_attribute)

    def on_connection(self, conn: Any) -> Self:
        """A copy that does all its work on ``conn``, inside whatever transaction the caller holds.

        The copy never commits or closes ``conn``; its own transactions become savepoints. Use it
        to make several services' writes one atomic change.
        """
        bound = copy.copy(self)

        @contextmanager
        def borrowed() -> Iterator[Any]:
            yield conn

        setattr(bound, self._connection_attribute, borrowed)
        return bound


class Audited(BaseModel):
    """Who created and last updated an audited record; the timestamps stay on each model.

    The database always supplies these; the defaults are what rows that predate attribution read as.
    """

    created_by: str = SYSTEM_USERNAME
    created_via: str | None = None
    updated_by: str = SYSTEM_USERNAME
    updated_via: str | None = None
