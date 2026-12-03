"""Honour X-Forwarded-Proto/-For from the single reverse proxy in front of a `proxy`-mode Instance."""

from __future__ import annotations

from starlette.types import ASGIApp, Receive, Scope, Send


def _last(scope: Scope, name: bytes) -> str | None:
    values = [value.decode("latin1") for key, value in scope["headers"] if key == name]
    if not values:
        return None
    return ",".join(values).split(",")[-1].strip() or None


class ForwardedByOneProxy:
    """Take scheme and client from the entries appended by the one trusted proxy hop."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            proto = _last(scope, b"x-forwarded-proto")
            if proto in ("http", "https"):
                scope["scheme"] = proto.replace("http", "ws") if scope["type"] == "websocket" else proto
            client = _last(scope, b"x-forwarded-for")
            if client:
                scope["client"] = (client, 0)
        await self.app(scope, receive, send)
