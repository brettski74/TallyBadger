"""Route access Requirements: every route declares exactly one, as a FastAPI dependency.

``public`` needs nothing; ``signed_in`` needs a signed-in User whose password is
not due for a change; ``signed_in_password_due`` also admits a User who must
change their password (only /auth/me, /auth/password, /auth/password-check
and /auth/logout use it).
``requires(*permissions)`` needs a signed-in User whose Role grants every named
Permission (#331), or an API key whose effective Permissions (the key's own
Permissions intersected with its User's Role) do. An ``Authorization: Bearer``
request never reads or sets a Session cookie and skips the Origin check; it is
refused on every route that names no Permission.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import Depends, Request

from tallybadger.audit import Actor
from tallybadger.auth.permissions import ALL_PERMISSIONS
from tallybadger.auth.service import AuthService, SignedInUser, get_auth_service
from tallybadger.core.config import get_settings

SESSION_COOKIE = "tallybadger_session"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class InvalidApiKey(Exception):
    """A Bearer secret that names no live API key; answered with 401."""


class SignInRequired(Exception):
    """No live Session; answered with 401 and whether any User exists yet."""

    def __init__(self, users_exist: bool) -> None:
        self.users_exist = users_exist


class AccessRefused(Exception):
    """Signed in but not allowed; answered with 403."""

    def __init__(self, detail: str) -> None:
        self.detail = detail


class Requirement:
    """Base for route Requirements; the route walker test counts these."""

    name = "requirement"

    def __repr__(self) -> str:
        return f"<Requirement {self.name}>"


class Public(Requirement):
    name = "public"

    def __call__(self) -> None:
        return None


def authenticate(request: Request, auth: AuthService = Depends(get_auth_service)) -> SignedInUser:
    """The User behind the request's API key or Session cookie; tests override this."""
    scheme, _, secret = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer":
        user = auth.user_for_api_key(secret.strip())
        if user is None:
            raise InvalidApiKey()
    else:
        token = request.cookies.get(SESSION_COOKIE)
        user = auth.user_for_session(token) if token else None
        if user is None:
            raise SignInRequired(users_exist=auth.users_exist())
        if request.method in UNSAFE_METHODS:
            refuse_cross_origin(request, required=True)
    request.state.user = user
    return user


def request_actor(user: SignedInUser = Depends(authenticate)) -> Actor:
    """Who the request's changes are attributed to: the User, and the API key name when one was used."""
    return Actor(user.username, user.api_key_name)


def acting_auth_service(
    actor: Actor = Depends(request_actor), auth: AuthService = Depends(get_auth_service),
) -> AuthService:
    """The AuthService whose writes are attributed to the request's Actor."""
    return auth.acting_as(actor)


class SignedIn(Requirement):
    def __init__(self, *permissions: str, allow_password_due: bool = False, any_of: bool = False) -> None:
        self.permissions = permissions
        self.allow_password_due = allow_password_due
        self.any_of = any_of
        if permissions:
            self.name = (" or " if any_of else " and ").join(permissions)
        else:
            self.name = "signed-in (password due allowed)" if allow_password_due else "signed-in"

    def __call__(self, request: Request, user: SignedInUser = Depends(authenticate)) -> SignedInUser:
        if user.api_key_permissions is not None and not self.permissions:
            raise AccessRefused(
                f"API key refused: {request.method} {request.url.path} needs a signed-in User."
            )
        if user.must_change_password and not self.allow_password_due:
            raise AccessRefused(
                "Password change required: choose a new password before continuing."
            )
        missing = [p for p in self.permissions if p not in user.permissions]
        if self.any_of and len(missing) == len(self.permissions):
            raise AccessRefused(f"Missing permission {' or '.join(missing)}.")
        if missing and not self.any_of:
            raise AccessRefused(f"Missing permission {', '.join(missing)}.")
        return user


_permission_requirements: dict[tuple[str, ...], SignedIn] = {}


def requires(*permissions: str) -> SignedIn:
    """The Requirement for a route that needs every one of ``permissions``."""
    unknown = [p for p in permissions if p not in ALL_PERMISSIONS]
    if not permissions or unknown:
        raise ValueError(f"Not catalogued permissions: {unknown or permissions}")
    return _permission_requirements.setdefault(permissions, SignedIn(*permissions))


_any_permission_requirements: dict[tuple[str, ...], SignedIn] = {}


def requires_any(*permissions: str) -> SignedIn:
    """The Requirement for a route that needs at least one of ``permissions``; the route checks which."""
    unknown = [p for p in permissions if p not in ALL_PERMISSIONS]
    if len(permissions) < 2 or unknown:
        raise ValueError(f"Not catalogued permissions: {unknown or permissions}")
    return _any_permission_requirements.setdefault(permissions, SignedIn(*permissions, any_of=True))


def needs(*permissions: str) -> list:
    """``dependencies=`` for a route that needs every one of ``permissions``."""
    return [Depends(requires(*permissions))]


def refuse_cross_origin(request: Request, *, required: bool) -> None:
    """Refuse a request whose Origin (or Referer) is not this host or an allowed dev origin."""
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source:
        if required:
            raise AccessRefused(
                "Cross-origin request refused: no Origin or Referer header on a "
                f"{request.method} request signed in with a cookie."
            )
        return
    parts = urlsplit(source)
    host = request.headers.get("host", "")
    if parts.netloc == host:
        return
    if f"{parts.scheme}://{parts.netloc}" in get_settings().resolved_cors_allowed_origins():
        return
    raise AccessRefused(
        f"Cross-origin request refused: origin {parts.scheme}://{parts.netloc} "
        f"does not match host {host}."
    )


public = Public()
signed_in = SignedIn()
signed_in_password_due = SignedIn(allow_password_due=True)

REQUIRE_PUBLIC = [Depends(public)]
REQUIRE_SIGNED_IN = [Depends(signed_in)]
