"""Route access Requirements: every route declares exactly one, as a FastAPI dependency.

``public`` needs nothing; ``signed_in`` needs a signed-in User whose password is
not due for a change; ``signed_in_password_due`` also admits a User who must
change their password (only /auth/me, /auth/password,
/auth/password-check and /auth/logout use it).
``backup_export`` is ``signed_in`` that also accepts an API key carrying
``backup:export`` (the System API key, #328). An ``Authorization: Bearer`` request
never reads or sets a Session cookie and skips the Origin check; it is refused on
every route whose Requirement names no Permission the key carries.
Role Permissions for Users arrive with Roles (#331).
"""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import Depends, Request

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


class SignedIn(Requirement):
    def __init__(self, *, allow_password_due: bool, api_key_permission: str | None = None) -> None:
        self.allow_password_due = allow_password_due
        self.api_key_permission = api_key_permission
        self.name = "signed-in (password due allowed)" if allow_password_due else "signed-in"
        if api_key_permission:
            self.name += f" or API key with {api_key_permission}"

    def __call__(
        self, request: Request, auth: AuthService = Depends(get_auth_service)
    ) -> SignedInUser:
        scheme, _, secret = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            return self._api_key_user(request, auth, secret)
        token = request.cookies.get(SESSION_COOKIE)
        user = auth.user_for_session(token) if token else None
        if user is None:
            raise SignInRequired(users_exist=auth.users_exist())
        if request.method in UNSAFE_METHODS:
            refuse_cross_origin(request, required=True)
        if user.must_change_password and not self.allow_password_due:
            raise AccessRefused(
                "Password change required: choose a new password before continuing."
            )
        request.state.user = user
        return user

    def _api_key_user(self, request: Request, auth: AuthService, secret: str) -> SignedInUser:
        user = auth.user_for_api_key(secret.strip())
        if user is None:
            raise InvalidApiKey()
        if self.api_key_permission is None or self.api_key_permission not in (
            user.api_key_permissions or frozenset()
        ):
            raise AccessRefused(
                f"API key refused: {request.method} {request.url.path} needs a signed-in User."
            )
        request.state.user = user
        return user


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
signed_in = SignedIn(allow_password_due=False)
signed_in_password_due = SignedIn(allow_password_due=True)
backup_export = SignedIn(allow_password_due=False, api_key_permission="backup:export")

REQUIRE_PUBLIC = [Depends(public)]
REQUIRE_SIGNED_IN = [Depends(signed_in)]
