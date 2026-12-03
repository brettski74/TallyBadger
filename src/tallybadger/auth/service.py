"""Users and Sessions in PostgreSQL."""

from __future__ import annotations

import hashlib
import logging
import math
import secrets
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from psycopg import Connection

from tallybadger.auth.api_keys import ApiKeySecretError, parse_secret
from tallybadger.auth.passwords import (
    check_password_policy,
    hash_password,
    needs_rehash,
    normalize_username,
    verify_password,
)
from tallybadger.auth.throttle import LoginThrottle, login_throttle
from tallybadger.db import get_connection

logger = logging.getLogger("tallybadger.auth")

SYSTEM_USERNAME = "system"
SYSTEM_KEY_NAME = "System API key"
SYSTEM_KEY_PERMISSIONS = ("backup:export",)
IDLE_TIMEOUT = timedelta(hours=8)
ABSOLUTE_TIMEOUT = timedelta(days=7)
LAST_SEEN_RESOLUTION = timedelta(minutes=1)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


class UserNotFoundError(LookupError):
    """No such User."""


class UserExistsError(ValueError):
    """A User with that username already exists."""


class SystemUserError(ValueError):
    """The System user can't be edited or disabled."""


class WrongPasswordError(ValueError):
    """The current password given is wrong."""


class LoginThrottled(Exception):
    """Too many failed sign-ins for this username or from this IP; try again later."""

    def __init__(self, retry_after: timedelta) -> None:
        self.retry_after = retry_after
        super().__init__(f"Too many failed sign-ins. Try again in {_describe(retry_after)}.")


@dataclass(frozen=True)
class SignedInUser:
    """The User behind a request and the Session it came with."""

    user_id: int
    username: str
    must_change_password: bool
    session_token_hash: bytes | None = None
    api_key_permissions: frozenset[str] | None = None
    """Set when the request carried an API key instead of a Session cookie."""

    def identity(self) -> dict:
        """The /auth/me and /auth/login response; Roles arrive in #331."""
        return {
            "username": self.username,
            "role": None,
            "permissions": [],
            "must_change_password": self.must_change_password,
        }


class AuthService:
    def __init__(
        self,
        connection_factory: Callable[[], AbstractContextManager[Connection]] = get_connection,
        clock: Callable[[], datetime] = utc_now,
        throttle: LoginThrottle | None = None,
    ) -> None:
        self._connect = connection_factory
        self._clock = clock
        self._throttle = throttle if throttle is not None else LoginThrottle(clock)

    def users_exist(self) -> bool:
        """Whether any User other than the System user exists."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT EXISTS (SELECT 1 FROM users WHERE username <> %s)", (SYSTEM_USERNAME,)
            ).fetchone()
        return bool(_first(row))

    def create_user(
        self, username: str, password: str, *, must_change_password: bool = False, by: str | None = None,
    ) -> str:
        name = normalize_username(username)
        if name == SYSTEM_USERNAME:
            raise UserExistsError(f"Username {SYSTEM_USERNAME!r} is reserved for the System user.")
        check_password_policy(password)
        now = self._clock()
        with self._connect() as conn:
            row = conn.execute(
                """
                INSERT INTO users (username, password_hash, must_change_password,
                                   password_changed_at, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (username) DO NOTHING
                RETURNING id
                """,
                (name, hash_password(password), must_change_password, now, now, now),
            ).fetchone()
        if row is None:
            raise UserExistsError(f"User {name!r} already exists.")
        logger.info("Created User %s%s", name, _by(by))
        return name

    def list_users(self) -> list[dict]:
        """Every User, the System user first, then by username."""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {_USER_COLUMNS_SQL} FROM users ORDER BY username <> %s, username",
                (SYSTEM_USERNAME,),
            ).fetchall()
        return [_user_row(row) for row in rows]

    def get_user(self, username: str) -> dict:
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {_USER_COLUMNS_SQL} FROM users WHERE username = %s",
                (username.strip().lower(),),
            ).fetchone()
        if row is None:
            raise UserNotFoundError(f"No User named {username.strip().lower()!r}.")
        return _user_row(row)

    def set_active(self, username: str, active: bool, *, by: str | None = None) -> None:
        """Enable or disable a User; disabling ends all their Sessions."""
        _refuse_system_user(username)
        with self._connect() as conn:
            user_id = self._user_id(conn, username)
            conn.execute("UPDATE users SET is_active = %s, updated_at = %s WHERE id = %s",
                         (active, self._clock(), user_id))
            if not active:
                conn.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))
        logger.info("%s User %s%s", "Enabled" if active else "Disabled", username.strip().lower(), _by(by))

    def set_password(self, username: str, password: str) -> None:
        """Set a password without forcing a change (dev bootstrap only)."""
        check_password_policy(password)
        now = self._clock()
        with self._connect() as conn:
            user_id = self._user_id(conn, username)
            conn.execute(
                """
                UPDATE users SET password_hash = %s, must_change_password = FALSE,
                                 password_changed_at = %s, updated_at = %s
                WHERE id = %s
                """,
                (hash_password(password), now, now, user_id),
            )

    def reset_password(self, username: str, password: str, *, by: str | None = None) -> None:
        """Set a temporary password the User must change; ends all their Sessions."""
        _refuse_system_user(username)
        check_password_policy(password)
        now = self._clock()
        with self._connect() as conn:
            user_id = self._user_id(conn, username)
            conn.execute(
                """
                UPDATE users SET password_hash = %s, must_change_password = TRUE,
                                 password_changed_at = %s, updated_at = %s
                WHERE id = %s
                """,
                (hash_password(password), now, now, user_id),
            )
            conn.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))
        logger.info("Reset password for User %s%s", username.strip().lower(), _by(by))

    def login(
        self, username: str, password: str, *, ip: str | None, user_agent: str | None
    ) -> tuple[str, SignedInUser] | None:
        """Start a Session; None when the username or password is wrong.

        Raises LoginThrottled, without checking the password, while this
        username or IP must wait after repeated failures.
        """
        name = username.strip().lower()
        wait = self._throttle.wait_before_attempt(name, ip)
        if wait > timedelta(0):
            logger.info("Throttled sign-in for username %r from %s", name, ip)
            raise LoginThrottled(wait)
        now = self._clock()
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM sessions WHERE last_seen_at <= %s OR created_at <= %s",
                (now - IDLE_TIMEOUT, now - ABSOLUTE_TIMEOUT),
            )
            row = _dict(conn.execute(
                """
                SELECT id, username, password_hash, must_change_password
                FROM users WHERE username = %s AND is_active AND username <> %s
                """,
                (name, SYSTEM_USERNAME),
            ).fetchone(), ("id", "username", "password_hash", "must_change_password"))
            if not verify_password(row["password_hash"] if row else None, password) or row is None:
                logger.info("Failed sign-in for username %r from %s", name, ip)
                self._throttle.failed(name, ip)
                return None
            if needs_rehash(row["password_hash"]):
                conn.execute("UPDATE users SET password_hash = %s WHERE id = %s",
                             (hash_password(password), row["id"]))
            token = secrets.token_urlsafe(32)
            conn.execute(
                """
                INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, ip, user_agent)
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (_token_hash(token), row["id"], now, now, ip, (user_agent or "")[:512] or None),
            )
        self._throttle.succeeded(name)
        logger.info("User %s signed in from %s", row["username"], ip)
        return token, SignedInUser(row["id"], row["username"], row["must_change_password"],
                                   _token_hash(token))

    def user_for_session(self, token: str) -> SignedInUser | None:
        """The User behind a live Session token; None when unknown or expired."""
        token_hash = _token_hash(token)
        now = self._clock()
        with self._connect() as conn:
            row = _dict(conn.execute(
                """
                SELECT u.id, u.username, u.must_change_password, s.created_at, s.last_seen_at
                FROM sessions s JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = %s AND u.is_active
                """,
                (token_hash,),
            ).fetchone(), ("id", "username", "must_change_password", "created_at", "last_seen_at"))
            if row is None:
                return None
            if now - row["last_seen_at"] > IDLE_TIMEOUT or now - row["created_at"] > ABSOLUTE_TIMEOUT:
                conn.execute("DELETE FROM sessions WHERE token_hash = %s", (token_hash,))
                return None
            if now - row["last_seen_at"] >= LAST_SEEN_RESOLUTION:
                conn.execute("UPDATE sessions SET last_seen_at = %s WHERE token_hash = %s",
                             (now, token_hash))
        return SignedInUser(row["id"], row["username"], row["must_change_password"], token_hash)

    def logout(self, user: SignedInUser) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = %s", (user.session_token_hash,))
        logger.info("User %s signed out", user.username)

    def change_own_password(self, user: SignedInUser, current: str, new: str) -> SignedInUser:
        """Change the User's password and end their other Sessions."""
        with self._connect() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE id = %s",
                               (user.user_id,)).fetchone()
            if not verify_password(_first(row), current):
                raise WrongPasswordError("Current password is incorrect.")
            check_password_policy(new)
            now = self._clock()
            conn.execute(
                """
                UPDATE users SET password_hash = %s, must_change_password = FALSE,
                                 password_changed_at = %s, updated_at = %s
                WHERE id = %s
                """,
                (hash_password(new), now, now, user.user_id),
            )
            conn.execute(
                "DELETE FROM sessions WHERE user_id = %s AND token_hash IS DISTINCT FROM %s",
                (user.user_id, user.session_token_hash),
            )
        logger.info("User %s changed their password", user.username)
        return SignedInUser(user.user_id, user.username, False, user.session_token_hash)

    def user_for_api_key(self, secret: str) -> SignedInUser | None:
        """The User behind a live API key; None when malformed, unknown, revoked or expired."""
        try:
            key = parse_secret(secret)
        except ApiKeySecretError:
            return None
        now = self._clock()
        with self._connect() as conn:
            row = _dict(conn.execute(
                """
                SELECT k.id AS key_row, k.secret_hash, k.permissions, k.last_used_at,
                       u.id, u.username
                FROM api_keys k JOIN users u ON u.id = k.user_id
                WHERE k.key_id = %s AND k.revoked_at IS NULL
                  AND (k.expires_at IS NULL OR k.expires_at > %s) AND u.is_active
                """,
                (key.key_id, now),
            ).fetchone(), ("key_row", "secret_hash", "permissions", "last_used_at", "id", "username"))
            if row is None or not key.matches(row["secret_hash"]):
                return None
            if row["last_used_at"] is None or now - row["last_used_at"] >= LAST_SEEN_RESOLUTION:
                conn.execute("UPDATE api_keys SET last_used_at = %s WHERE id = %s",
                             (now, row["key_row"]))
        return SignedInUser(row["id"], row["username"], False,
                            api_key_permissions=frozenset(row["permissions"]))

    def ensure_system_key(self, secret: str) -> None:
        """Make ``secret`` the one live System API key; revoke every other System key.

        The Instance .env is the source of truth (ADR-0005), so this runs at startup.
        """
        key = parse_secret(secret)
        now = self._clock()
        with self._connect() as conn:
            system_id = _first(conn.execute(
                "SELECT id FROM users WHERE username = %s", (SYSTEM_USERNAME,)
            ).fetchone())
            revoked = conn.execute(
                """
                UPDATE api_keys SET revoked_at = %s
                WHERE is_system AND revoked_at IS NULL AND key_id <> %s
                """,
                (now, key.key_id),
            ).rowcount
            conn.execute(
                """
                INSERT INTO api_keys (key_id, user_id, name, secret_hash, permissions, is_system)
                VALUES (%s, %s, %s, %s, %s, TRUE)
                ON CONFLICT (key_id) DO UPDATE SET
                  user_id = EXCLUDED.user_id, name = EXCLUDED.name,
                  secret_hash = EXCLUDED.secret_hash, permissions = EXCLUDED.permissions,
                  is_system = TRUE, expires_at = NULL, revoked_at = NULL
                """,
                (key.key_id, system_id, SYSTEM_KEY_NAME, key.hash, list(SYSTEM_KEY_PERMISSIONS)),
            )
        if revoked:
            logger.info("Revoked %d stale System API key(s)", revoked)

    def _user_id(self, conn: Connection, username: str) -> int:
        name = username.strip().lower()
        row = conn.execute(
            "SELECT id FROM users WHERE username = %s AND username <> %s", (name, SYSTEM_USERNAME)
        ).fetchone()
        if row is None:
            raise UserNotFoundError(f"No User named {name!r}.")
        return _first(row)


_USER_COLUMNS = (
    "username", "is_active", "must_change_password", "password_changed_at", "created_at", "updated_at",
)
_USER_COLUMNS_SQL = ", ".join(_USER_COLUMNS)


def _user_row(row) -> dict:
    user = _dict(row, _USER_COLUMNS)
    return {**user, "is_system": user["username"] == SYSTEM_USERNAME}


def _refuse_system_user(username: str) -> None:
    if username.strip().lower() == SYSTEM_USERNAME:
        raise SystemUserError("The System user can't be edited or disabled.")


def _by(actor: str | None) -> str:
    return f" (by {actor})" if actor else ""


def _describe(wait: timedelta) -> str:
    seconds = math.ceil(wait.total_seconds())
    if seconds >= 120:
        return f"{math.ceil(seconds / 60)} minutes"
    return "1 second" if seconds == 1 else f"{seconds} seconds"


def _first(row):
    if row is None:
        return None
    return next(iter(row.values())) if isinstance(row, dict) else row[0]


def _dict(row, columns: tuple[str, ...]) -> dict | None:
    if row is None or isinstance(row, dict):
        return row
    return dict(zip(columns, row))


def get_auth_service() -> AuthService:
    return AuthService(throttle=login_throttle)
