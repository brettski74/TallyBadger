"""Users and Sessions in PostgreSQL."""

from __future__ import annotations

import hashlib
import logging
import math
import secrets
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from psycopg import Connection

from tallybadger.audit import SYSTEM_USERNAME, ActsAs
from tallybadger.auth.api_keys import ApiKeySecretError, effective_permissions, new_secret, parse_secret
from tallybadger.auth.permissions import (
    ADMINISTRATOR,
    ALL_PERMISSIONS,
    SYSTEM_ROLE,
    check_permissions,
)
from tallybadger.auth.passwords import (
    MAX_PASSWORD_LENGTH,
    generate_temporary_password,
    PasswordPolicyError,
    hash_password,
    needs_rehash,
    normalize_username,
    verify_password,
)
from tallybadger.auth.policy import INSTANCE_USER_INPUT, PasswordCheck, check_password
from tallybadger.auth.security_settings import (
    SecuritySettings,
    load_security_settings,
    load_security_settings_audit,
    save_security_settings,
)
from tallybadger.core.config import get_settings
from tallybadger.auth.throttle import LoginThrottle, login_throttle
from tallybadger.db import get_connection

logger = logging.getLogger("tallybadger.auth")

SYSTEM_KEY_NAME = "System API key"
SYSTEM_KEY_PERMISSIONS = ("backup:export",)
LAST_SEEN_RESOLUTION = timedelta(minutes=1)
TEMPORARY_PASSWORD_LENGTH = 16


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


class RoleNotFoundError(LookupError):
    """No Role with that id."""


class RoleExistsError(ValueError):
    """A Role with that name already exists."""


class RoleNameError(ValueError):
    """A Role name that is blank or too long."""


class BuiltInRoleError(ValueError):
    """Built-in Roles can't be edited or deleted."""


class RoleInUseError(ValueError):
    """The Role is still assigned to Users."""


class SystemRoleError(ValueError):
    """The System Role belongs to the System user only."""


class ApiKeyNotFoundError(LookupError):
    """No API key with that id."""


class ApiKeyExistsError(ValueError):
    """The owner already has a live API key with that name."""


class ApiKeyInvalidError(ValueError):
    """A bad API key name, Permission list or expiry."""


class ApiKeyAccessError(PermissionError):
    """Another User's API key, without ``users:manage``."""


class SystemApiKeyError(ValueError):
    """The System API key can't be revoked through the API."""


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
    """The key's own Permissions; set when the request carried an API key instead of a Session cookie."""
    role: str | None = None
    permissions: frozenset[str] = frozenset()
    """What the request may do: the Role's Permissions, intersected with the key's for an API key."""
    api_key_name: str | None = None
    """The API key's name, for audit attribution; set with ``api_key_permissions``."""
    key_user_role_permissions: frozenset[str] | None = None
    """The User's Role's Permissions before the key's are intersected in; set with ``api_key_permissions``."""

    @property
    def role_grants(self) -> frozenset[str]:
        """What the User's Role grants, whatever the request authenticated with (#365)."""
        if self.key_user_role_permissions is not None:
            return self.key_user_role_permissions
        return self.permissions

    def identity(self) -> dict:
        """The /auth/me and /auth/login response."""
        return {
            "username": self.username,
            "role": self.role,
            "permissions": [p for p in ALL_PERMISSIONS if p in self.permissions],
            "must_change_password": self.must_change_password,
        }


class AuthService(ActsAs):
    _connection_attribute = "_connect"

    def __init__(
        self,
        connection_factory: Callable[[], AbstractContextManager[Connection]] = get_connection,
        clock: Callable[[], datetime] = utc_now,
        instance_name: str | None = None,
        throttle: LoginThrottle | None = None,
    ) -> None:
        self._connect = connection_factory
        self._clock = clock
        self._instance_name = instance_name
        self._throttle = throttle if throttle is not None else LoginThrottle(clock)

    def security_settings(self) -> SecuritySettings:
        with self._connect() as conn:
            return load_security_settings(conn)

    def security_settings_audit(self) -> dict:
        """Who created and last updated the Security settings: the six audit fields."""
        with self._connect() as conn:
            return load_security_settings_audit(conn)

    def update_security_settings(self, **changes) -> SecuritySettings:
        """Apply and store Security settings; raises SecuritySettingsError and stores nothing when invalid."""
        with self._connect() as conn:
            settings = load_security_settings(conn).updated(**changes)
            save_security_settings(conn, settings, self._clock())
        logger.info("Security settings changed: %s", ", ".join(sorted(changes)) or "nothing")
        return settings

    def check_password(self, username: str, password: str, *, history: bool = True) -> PasswordCheck:
        """The policy verdict and zxcvbn feedback for ``username`` choosing ``password``.

        ``history=False`` skips the history rule, so checking another User's
        password reveals nothing about the passwords they have used.
        """
        with self._connect() as conn:
            settings = load_security_settings(conn)
            user_id = None
            if history:
                user_id = _first(conn.execute("SELECT id FROM users WHERE username = %s",
                                              (username.strip().lower(),)).fetchone())
            return self._check(conn, settings, user_id, username, password)

    def users_exist(self) -> bool:
        """Whether any User other than the System user exists."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT EXISTS (SELECT 1 FROM users WHERE username <> %s)", (SYSTEM_USERNAME,)
            ).fetchone()
        return bool(_first(row))

    def create_user(
        self, username: str, password: str, *, must_change_password: bool = False,
        role_id: int | None = None, by: str | None = None,
    ) -> str:
        """Create a User with the Role ``role_id``, or Administrator when None (``create-admin``)."""
        return self._create_user(username, password, must_change_password, role_id, by)[0]

    def create_user_with_temporary_password(
        self, username: str, *, role_id: int, by: str | None = None,
    ) -> tuple[str, str]:
        """Create a User with a generated temporary password; returns the username and that password."""
        return self._create_user(username, None, True, role_id, by)

    def _create_user(
        self, username: str, password: str | None, must_change_password: bool,
        role_id: int | None, by: str | None,
    ) -> tuple[str, str]:
        name = normalize_username(username)
        if name == SYSTEM_USERNAME:
            raise UserExistsError(f"Username {SYSTEM_USERNAME!r} is reserved for the System user.")
        now = self._clock()
        with self._connect() as conn:
            role = self._assignable_role(conn, name, role_id)
            settings = load_security_settings(conn)
            temporary = password is None
            if password is None:
                password = self._temporary_password(conn, settings, name)
            else:
                self._enforce(conn, settings, None, name, password)
            password_hash = hash_password(password)
            row = conn.execute(
                """
                INSERT INTO users (username, password_hash, must_change_password, role_id,
                                   password_changed_at, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (username) DO NOTHING
                RETURNING id
                """,
                (name, password_hash, must_change_password, role["id"], now, now, now),
            ).fetchone()
            if row is not None and not temporary:
                self._remember(conn, settings, _first(row), password_hash, now)
        if row is None:
            raise UserExistsError(f"User {name!r} already exists.")
        logger.info("Created User %s with Role %s%s", name, role["name"], _by(by))
        return name, password

    def set_role(self, username: str, role_id: int, *, by: str | None = None) -> None:
        """Give a User another Role; a change ends all their Sessions."""
        _refuse_system_user(username)
        name = username.strip().lower()
        with self._connect() as conn:
            user_id = self._user_id(conn, username)
            role = self._assignable_role(conn, name, role_id)
            old = _first(conn.execute(
                "SELECT r.name AS role_name FROM users u JOIN roles r ON r.id = u.role_id WHERE u.id = %s",
                (user_id,),
            ).fetchone())
            if old == role["name"]:
                return
            conn.execute("UPDATE users SET role_id = %s, updated_at = %s WHERE id = %s",
                         (role["id"], self._clock(), user_id))
            conn.execute("DELETE FROM sessions WHERE user_id = %s", (user_id,))
        logger.info("Changed Role of User %s from %s to %s%s", name, old, role["name"], _by(by))

    def list_roles(self) -> list[dict]:
        """Every Role with its Permissions (catalogue order) and the usernames holding it."""
        with self._connect() as conn:
            rows = conn.execute(f"SELECT {_ROLE_COLUMNS_SQL} FROM roles r ORDER BY NOT r.is_builtin, r.id").fetchall()
        return [_role_row(row) for row in rows]

    def get_role(self, role_id: int) -> dict:
        with self._connect() as conn:
            return self._role(conn, role_id)

    def create_role(self, name: str, permissions: list[str], *, by: str | None = None) -> dict:
        role_name = _role_name(name)
        granted = check_permissions(permissions)
        now = self._clock()
        with self._connect() as conn:
            row = conn.execute(
                """
                INSERT INTO roles (name, created_at, updated_at) VALUES (%s, %s, %s)
                ON CONFLICT (name) DO NOTHING RETURNING id
                """,
                (role_name, now, now),
            ).fetchone()
            if row is None:
                raise RoleExistsError(f"Role {role_name!r} already exists.")
            role_id = _first(row)
            _grant(conn, role_id, granted)
        logger.info("Created Role %s with %s%s", role_name, _describe_permissions(granted), _by(by))
        return self.get_role(role_id)

    def update_role(
        self, role_id: int, *, name: str | None = None, permissions: list[str] | None = None,
        by: str | None = None,
    ) -> dict:
        """Rename a custom Role and/or replace its Permissions; its Users' next requests see the change."""
        new_name = _role_name(name) if name is not None else None
        granted = check_permissions(permissions) if permissions is not None else None
        with self._connect() as conn:
            role = self._editable_role(conn, role_id)
            if new_name is not None and new_name != role["name"]:
                clash = conn.execute("SELECT 1 FROM roles WHERE name = %s AND id <> %s",
                                     (new_name, role_id)).fetchone()
                if clash is not None:
                    raise RoleExistsError(f"Role {new_name!r} already exists.")
                conn.execute("UPDATE roles SET name = %s WHERE id = %s", (new_name, role_id))
            if granted is not None:
                conn.execute("DELETE FROM role_permissions WHERE role_id = %s", (role_id,))
                _grant(conn, role_id, granted)
            conn.execute("UPDATE roles SET updated_at = %s WHERE id = %s", (self._clock(), role_id))
            updated = self._role(conn, role_id)
        renamed = f" (was {role['name']})" if updated["name"] != role["name"] else ""
        logger.info("Updated Role %s%s to %s%s", updated["name"], renamed,
                    _describe_permissions(updated["permissions"]), _by(by))
        return updated

    def delete_role(self, role_id: int, *, by: str | None = None) -> None:
        with self._connect() as conn:
            role = self._editable_role(conn, role_id)
            if role["users"]:
                raise RoleInUseError(
                    f"Role {role['name']} is still assigned to Users {', '.join(role['users'])}."
                )
            conn.execute("DELETE FROM roles WHERE id = %s", (role_id,))
        logger.info("Deleted Role %s%s", role["name"], _by(by))

    def list_users(self) -> list[dict]:
        """Every User, the System user first, then by username."""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {_USER_COLUMNS_SQL} FROM users u JOIN roles r ON r.id = u.role_id "
                "ORDER BY u.username <> %s, u.username",
                (SYSTEM_USERNAME,),
            ).fetchall()
        return [_user_row(row) for row in rows]

    def get_user(self, username: str) -> dict:
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {_USER_COLUMNS_SQL} FROM users u JOIN roles r ON r.id = u.role_id "
                "WHERE u.username = %s",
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
        now = self._clock()
        with self._connect() as conn:
            user_id = self._user_id(conn, username)
            self._write_password(conn, user_id, username, password, now, must_change=False)

    def reset_password(self, username: str, *, by: str | None = None) -> str:
        """Give the User a generated temporary password and end all their Sessions; returns the password."""
        _refuse_system_user(username)
        now = self._clock()
        with self._connect() as conn:
            user_id = self._user_id(conn, username)
            password = self._temporary_password(conn, load_security_settings(conn), username)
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
        return password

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
            settings = load_security_settings(conn)
            conn.execute(
                "DELETE FROM sessions WHERE last_seen_at <= %s OR created_at <= %s",
                (now - settings.idle_timeout, now - settings.max_lifetime),
            )
            row = _dict(conn.execute(
                f"""
                SELECT u.id, u.username, u.password_hash, u.must_change_password, {_ROLE_OF_USER_SQL}
                FROM users u JOIN roles r ON r.id = u.role_id
                WHERE u.username = %s AND u.is_active AND u.username <> %s
                """,
                (name, SYSTEM_USERNAME),
            ).fetchone(), ("id", "username", "password_hash", "must_change_password", "role_name",
                           "role_permissions"))
            if not verify_password(row["password_hash"] if row else None, password) or row is None:
                logger.info("Failed sign-in for username %r from %s", name, ip)
                self._throttle.failed(name, ip)
                return None
            if row["must_change_password"]:
                # A temporary password is good for one sign-in; that Session chooses the next password.
                conn.execute("UPDATE users SET password_hash = NULL WHERE id = %s", (row["id"],))
            elif needs_rehash(row["password_hash"]):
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
                                   _token_hash(token), role=row["role_name"],
                                   permissions=frozenset(row["role_permissions"]))

    def user_for_session(self, token: str) -> SignedInUser | None:
        """The User behind a live Session token; None when unknown or expired."""
        token_hash = _token_hash(token)
        now = self._clock()
        with self._connect() as conn:
            row = _dict(conn.execute(
                f"""
                SELECT u.id, u.username, u.must_change_password, s.created_at, s.last_seen_at,
                       {_ROLE_OF_USER_SQL}
                FROM sessions s JOIN users u ON u.id = s.user_id JOIN roles r ON r.id = u.role_id
                WHERE s.token_hash = %s AND u.is_active
                """,
                (token_hash,),
            ).fetchone(), ("id", "username", "must_change_password", "created_at", "last_seen_at",
                           "role_name", "role_permissions"))
            if row is None:
                return None
            settings = load_security_settings(conn)
            if (now - row["last_seen_at"] > settings.idle_timeout
                    or now - row["created_at"] > settings.max_lifetime):
                conn.execute("DELETE FROM sessions WHERE token_hash = %s", (token_hash,))
                return None
            if now - row["last_seen_at"] >= LAST_SEEN_RESOLUTION:
                conn.execute("UPDATE sessions SET last_seen_at = %s WHERE token_hash = %s",
                             (now, token_hash))
        return SignedInUser(row["id"], row["username"], row["must_change_password"], token_hash,
                            role=row["role_name"], permissions=frozenset(row["role_permissions"]))

    def logout(self, user: SignedInUser) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = %s", (user.session_token_hash,))
        logger.info("User %s signed out", user.username)

    def change_own_password(self, user: SignedInUser, current: str, new: str) -> SignedInUser:
        """Change the User's password and end their other Sessions.

        A User who must change their password signed in with a temporary password, which that sign-in
        used up, so ``current`` is not checked for them.
        """
        with self._connect() as conn:
            row = conn.execute("SELECT password_hash FROM users WHERE id = %s",
                               (user.user_id,)).fetchone()
            if not user.must_change_password and not verify_password(_first(row), current):
                raise WrongPasswordError("Current password is incorrect.")
            self._write_password(conn, user.user_id, user.username, new, self._clock(),
                                 must_change=False)
            conn.execute(
                "DELETE FROM sessions WHERE user_id = %s AND token_hash IS DISTINCT FROM %s",
                (user.user_id, user.session_token_hash),
            )
        logger.info("User %s changed their password", user.username)
        return replace(user, must_change_password=False)

    def _write_password(self, conn: Connection, user_id: int, username: str, password: str,
                        now: datetime, *, must_change: bool) -> None:
        settings = load_security_settings(conn)
        self._enforce(conn, settings, user_id, username, password)
        password_hash = hash_password(password)
        conn.execute(
            """
            UPDATE users SET password_hash = %s, must_change_password = %s,
                             password_changed_at = %s, updated_at = %s
            WHERE id = %s
            """,
            (password_hash, must_change, now, now, user_id),
        )
        self._remember(conn, settings, user_id, password_hash, now)

    def _check(self, conn: Connection, settings: SecuritySettings, user_id: int | None,
               username: str, password: str) -> PasswordCheck:
        history: list[str] = []
        if user_id is not None and settings.password_history > 0:
            history = [_first(r) for r in conn.execute(
                """
                SELECT password_hash FROM user_password_history WHERE user_id = %s
                ORDER BY created_at DESC, id DESC LIMIT %s
                """,
                (user_id, settings.password_history),
            ).fetchall()]
        instance = self._instance_name if self._instance_name is not None else get_settings().instance_name
        return check_password(
            password, settings.policy,
            user_inputs=[username.strip().lower(), instance, INSTANCE_USER_INPUT],
            history_hashes=history,
        )

    def _temporary_password(self, conn: Connection, settings: SecuritySettings, username: str) -> str:
        """A generated password at least the minimum length, longer when the strength rule needs it."""
        for length in range(max(settings.password_min_length, TEMPORARY_PASSWORD_LENGTH), MAX_PASSWORD_LENGTH + 1, 4):
            password = generate_temporary_password(length)
            if self._check(conn, settings, None, username, password).acceptable:
                return password
        raise PasswordPolicyError("No temporary password meets the Security settings; lower the crack time.")

    def _enforce(self, conn: Connection, settings: SecuritySettings, user_id: int | None,
                 username: str, password: str) -> None:
        result = self._check(conn, settings, user_id, username, password)
        if not result.acceptable:
            raise PasswordPolicyError(result.failure)

    def _remember(self, conn: Connection, settings: SecuritySettings, user_id: int,
                  password_hash: str, now: datetime) -> None:
        """Add the new current password to the User's history and keep only the last N."""
        conn.execute(
            "INSERT INTO user_password_history (user_id, password_hash, created_at) VALUES (%s, %s, %s)",
            (user_id, password_hash, now),
        )
        conn.execute(
            """
            DELETE FROM user_password_history WHERE user_id = %s AND id NOT IN (
              SELECT id FROM user_password_history WHERE user_id = %s
              ORDER BY created_at DESC, id DESC LIMIT %s)
            """,
            (user_id, user_id, settings.password_history),
        )

    def user_for_api_key(self, secret: str) -> SignedInUser | None:
        """The User behind a live API key; None when malformed, unknown, revoked or expired."""
        try:
            key = parse_secret(secret)
        except ApiKeySecretError:
            return None
        now = self._clock()
        with self._connect() as conn:
            row = _dict(conn.execute(
                f"""
                SELECT k.id AS key_row, k.name AS key_name, k.secret_hash, k.permissions, k.last_used_at,
                       k.is_system, u.id, u.username, u.must_change_password, {_ROLE_OF_USER_SQL}
                FROM api_keys k JOIN users u ON u.id = k.user_id JOIN roles r ON r.id = u.role_id
                WHERE k.key_id = %s AND k.revoked_at IS NULL
                  AND (k.expires_at IS NULL OR k.expires_at > %s) AND u.is_active
                """,
                (key.key_id, now),
            ).fetchone(), ("key_row", "key_name", "secret_hash", "permissions", "last_used_at", "is_system", "id",
                           "username", "must_change_password", "role_name", "role_permissions"))
            if row is None or not key.matches(row["secret_hash"]):
                return None
            if row["last_used_at"] is None or now - row["last_used_at"] >= LAST_SEEN_RESOLUTION:
                conn.execute("UPDATE api_keys SET last_used_at = %s WHERE id = %s",
                             (now, row["key_row"]))
        key_permissions = frozenset(row["permissions"])
        password_due = row["must_change_password"] and not row["is_system"]
        return SignedInUser(row["id"], row["username"], password_due,
                            api_key_permissions=key_permissions, role=row["role_name"],
                            api_key_name=row["key_name"],
                            key_user_role_permissions=frozenset(row["role_permissions"]),
                            permissions=effective_permissions(key_permissions, row["role_permissions"]))

    def get_user_id(self, username: str) -> int:
        with self._connect() as conn:
            return self._user_id(conn, username)

    def create_api_key(
        self, owner: SignedInUser, name: str, permissions: list[str],
        expires_at: datetime | None = None,
    ) -> dict:
        """Create an API key for ``owner``; the result carries its ``secret``, which is never stored or shown again."""
        key_name = name.strip()
        if not 1 <= len(key_name) <= API_KEY_NAME_MAX:
            raise ApiKeyInvalidError(
                f"API key name must be 1-{API_KEY_NAME_MAX} characters (got {len(key_name)})."
            )
        granted = check_permissions(permissions)
        if not granted:
            raise ApiKeyInvalidError(f"API key {key_name!r} needs at least one permission.")
        beyond = [p for p in granted if p not in owner.permissions]
        if beyond:
            raise ApiKeyInvalidError(
                f"API key {key_name!r} can't have permissions your Role lacks: {', '.join(beyond)}."
            )
        now = self._clock()
        if expires_at is not None and expires_at <= now:
            raise ApiKeyInvalidError(
                f"API key {key_name} expiry {expires_at.isoformat()} is not in the future."
            )
        secret = new_secret()
        with self._connect() as conn:
            clash = conn.execute(
                "SELECT 1 FROM api_keys WHERE user_id = %s AND name = %s AND revoked_at IS NULL",
                (owner.user_id, key_name),
            ).fetchone()
            if clash is not None:
                raise ApiKeyExistsError(f"You already have an API key named {key_name!r}.")
            key_row = _first(conn.execute(
                """
                INSERT INTO api_keys (key_id, user_id, name, secret_hash, permissions, expires_at, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id
                """,
                (secret.key_id, owner.user_id, key_name, secret.hash, granted, expires_at, now),
            ).fetchone())
            key = self._api_key(conn, key_row)
        logger.info("Created API key %s for User %s with %s", key_name, key["username"],
                    _describe_permissions(granted))
        return {**key, "secret": secret.secret}

    def list_api_keys(self, user_id: int | None) -> list[dict]:
        """``user_id``'s API keys, or everyone's when None, newest first within each User."""
        where, params = ("WHERE k.user_id = %s", (user_id,)) if user_id is not None else ("", ())
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT {_API_KEY_COLUMNS_SQL} FROM api_keys k JOIN users u ON u.id = k.user_id "
                f"{where} ORDER BY u.username <> %s, u.username, k.created_at DESC, k.id DESC",
                (*params, SYSTEM_USERNAME),
            ).fetchall()
        return [_api_key_row(row) for row in rows]

    def revoke_api_key(self, key_id: int, actor: SignedInUser) -> None:
        """Revoke a key: your own, or anyone's with ``users:manage``. The row stays; revoking twice changes nothing."""
        with self._connect() as conn:
            key = self._api_key(conn, key_id)
            if key["user_id"] != actor.user_id and "users:manage" not in actor.permissions:
                raise ApiKeyAccessError("Missing permission users:manage.")
            if key["is_system"]:
                raise SystemApiKeyError(
                    "The System API key can't be revoked; replace it with tbad rotate-service-key."
                )
            if key["revoked_at"] is not None:
                return
            conn.execute("UPDATE api_keys SET revoked_at = %s WHERE id = %s", (self._clock(), key_id))
        logger.info("Revoked API key %s of User %s%s", key["name"], key["username"], _by(actor.username))

    def _api_key(self, conn: Connection, key_id: int) -> dict:
        row = conn.execute(
            f"SELECT {_API_KEY_COLUMNS_SQL} FROM api_keys k JOIN users u ON u.id = k.user_id WHERE k.id = %s",
            (key_id,),
        ).fetchone()
        if row is None:
            raise ApiKeyNotFoundError(f"No API key with id {key_id}.")
        return _api_key_row(row)

    def ensure_system_key(self, secret: str) -> None:
        """Make ``secret`` the one live System API key; revoke every other System key.

        The Instance .env is the source of truth (ADR-0005), so this runs at startup.
        """
        with self._connect() as conn:
            ensure_system_key(conn, secret, self._clock())

    def _user_id(self, conn: Connection, username: str) -> int:
        name = username.strip().lower()
        row = conn.execute(
            "SELECT id FROM users WHERE username = %s AND username <> %s", (name, SYSTEM_USERNAME)
        ).fetchone()
        if row is None:
            raise UserNotFoundError(f"No User named {name!r}.")
        return _first(row)

    def _role(self, conn: Connection, role_id: int) -> dict:
        row = conn.execute(f"SELECT {_ROLE_COLUMNS_SQL} FROM roles r WHERE r.id = %s", (role_id,)).fetchone()
        if row is None:
            raise RoleNotFoundError(f"No Role with id {role_id}.")
        return _role_row(row)

    def _editable_role(self, conn: Connection, role_id: int) -> dict:
        role = self._role(conn, role_id)
        if role["is_builtin"]:
            raise BuiltInRoleError(f"Built-in Role {role['name']!r} can't be edited or deleted.")
        return role

    def _assignable_role(self, conn: Connection, username: str, role_id: int | None) -> dict:
        if role_id is None:
            row = conn.execute("SELECT id, name FROM roles WHERE name = %s", (ADMINISTRATOR,)).fetchone()
        else:
            row = conn.execute("SELECT id, name FROM roles WHERE id = %s", (role_id,)).fetchone()
        role = _dict(row, ("id", "name"))
        if role is None:
            raise RoleNotFoundError(f"No Role with id {role_id}.")
        if role["name"] == SYSTEM_ROLE:
            raise SystemRoleError(
                f"The System Role belongs to the System user and can't be assigned to {username}."
            )
        return role


_AUDITORS = ("created_by", "created_via", "updated_by", "updated_via")
_USER_COLUMNS = (
    "username", "is_active", "must_change_password", "password_changed_at", "created_at", "updated_at",
    "role_id", "role", *_AUDITORS,
)
_USER_COLUMNS_SQL = (
    "u.username, u.is_active, u.must_change_password, u.password_changed_at, u.created_at, "
    "u.updated_at, u.role_id, r.name AS role, u.created_by, u.created_via, u.updated_by, u.updated_via"
)
_ROLE_OF_USER_SQL = (
    "r.name AS role_name, "
    "ARRAY(SELECT permission FROM role_permissions WHERE role_id = u.role_id) AS role_permissions"
)
_ROLE_COLUMNS = ("id", "name", "is_builtin", "permissions", "users", "created_at", "updated_at", *_AUDITORS)
_ROLE_COLUMNS_SQL = (
    "r.id, r.name, r.is_builtin, "
    "ARRAY(SELECT permission FROM role_permissions WHERE role_id = r.id) AS permissions, "
    "ARRAY(SELECT username FROM users WHERE role_id = r.id ORDER BY username) AS users, "
    "r.created_at, r.updated_at, r.created_by, r.created_via, r.updated_by, r.updated_via"
)
ROLE_NAME_MAX = 64
API_KEY_NAME_MAX = 100
_API_KEY_COLUMNS = (
    "id", "name", "user_id", "username", "permissions", "is_system", "created_at", "last_used_at",
    "expires_at", "revoked_at", "updated_at", *_AUDITORS,
)
_API_KEY_COLUMNS_SQL = (
    "k.id, k.name, k.user_id, u.username, k.permissions, k.is_system, k.created_at, k.last_used_at, "
    "k.expires_at, k.revoked_at, k.updated_at, k.created_by, k.created_via, k.updated_by, k.updated_via"
)


def _api_key_row(row) -> dict:
    key = _dict(row, _API_KEY_COLUMNS)
    granted = set(key["permissions"])
    return {**key, "permissions": [p for p in ALL_PERMISSIONS if p in granted]}


def _role_row(row) -> dict:
    role = _dict(row, _ROLE_COLUMNS)
    granted = set(role["permissions"])
    return {**role, "permissions": [p for p in ALL_PERMISSIONS if p in granted]}


def _role_name(name: str) -> str:
    stripped = name.strip()
    if not 1 <= len(stripped) <= ROLE_NAME_MAX:
        raise RoleNameError(f"Role name must be 1-{ROLE_NAME_MAX} characters (got {len(stripped)}).")
    return stripped


def _grant(conn: Connection, role_id: int, permissions: list[str]) -> None:
    for permission in permissions:
        conn.execute("INSERT INTO role_permissions (role_id, permission) VALUES (%s, %s)",
                     (role_id, permission))


def _describe_permissions(permissions: list[str]) -> str:
    return ", ".join(permissions) if permissions else "no permissions"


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


def ensure_system_key(conn: Connection, secret: str, now: datetime) -> None:
    """Make ``secret`` the one live System API key on ``conn``; revoke every other System key."""
    key = parse_secret(secret)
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
