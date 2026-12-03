"""Security settings (#334): the single row that sets the password policy and Session lifetimes."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta

from psycopg import Connection

from tallybadger.audit import AUDIT_COLUMNS, SYSTEM_USERNAME
from tallybadger.auth.policy import PasswordPolicy, attacker_rate, parse_duration

MIN_LENGTH_RANGE = (8, 128)
HISTORY_RANGE = (0, 24)
IDLE_TIMEOUT_RANGE = (parse_duration("5m"), parse_duration("30d"))
MAX_LIFETIME_LIMIT = parse_duration("365d")
COLUMNS = (
    "password_min_length",
    "password_history",
    "password_attacker",
    "password_crack_time",
    "session_idle_timeout",
    "session_max_lifetime",
)


class SecuritySettingsError(ValueError):
    """A Security setting is out of range or malformed."""


@dataclass(frozen=True)
class SecuritySettings:
    password_min_length: int = 12
    password_history: int = 3
    password_attacker: str = "identity-thief"
    password_crack_time: str = "3y"
    session_idle_timeout: str = "8h"
    session_max_lifetime: str = "7d"

    @property
    def policy(self) -> PasswordPolicy:
        return PasswordPolicy(
            min_length=self.password_min_length,
            history=self.password_history,
            attacker=self.password_attacker,
            crack_time=self.password_crack_time,
        )

    @property
    def idle_timeout(self) -> timedelta:
        return timedelta(seconds=parse_duration(self.session_idle_timeout))

    @property
    def max_lifetime(self) -> timedelta:
        return timedelta(seconds=parse_duration(self.session_max_lifetime))

    def as_dict(self) -> dict:
        return asdict(self)

    def updated(self, **changes) -> SecuritySettings:
        """These settings with ``changes`` applied, validated as a whole."""
        unknown = set(changes) - set(COLUMNS)
        if unknown:
            raise SecuritySettingsError(f"Unknown Security settings: {', '.join(sorted(unknown))}.")
        return replace(self, **changes).validated()

    def validated(self) -> SecuritySettings:
        _in_range("password_min_length", self.password_min_length, *MIN_LENGTH_RANGE)
        _in_range("password_history", self.password_history, *HISTORY_RANGE)
        try:
            attacker_rate(self.password_attacker)
            parse_duration(self.password_crack_time)
            idle = parse_duration(self.session_idle_timeout)
            lifetime = parse_duration(self.session_max_lifetime)
        except ValueError as exc:
            raise SecuritySettingsError(str(exc)) from exc
        if not IDLE_TIMEOUT_RANGE[0] <= idle <= IDLE_TIMEOUT_RANGE[1]:
            raise SecuritySettingsError("session_idle_timeout must be between 5m and 30d.")
        if not idle <= lifetime <= MAX_LIFETIME_LIMIT:
            raise SecuritySettingsError(
                "session_max_lifetime must be at least session_idle_timeout and at most 365d."
            )
        return replace(self, password_attacker=self.password_attacker.lower())


def _in_range(name: str, value: int, low: int, high: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise SecuritySettingsError(f"{name} must be a whole number from {low} to {high}.")


def load_security_settings(conn: Connection) -> SecuritySettings:
    row = conn.execute(f"SELECT {', '.join(COLUMNS)} FROM security_settings WHERE id = 1").fetchone()
    if row is None:
        return SecuritySettings()
    values = row if isinstance(row, dict) else dict(zip(COLUMNS, row))
    return SecuritySettings(**{c: values[c] for c in COLUMNS})


def load_security_settings_audit(conn: Connection) -> dict:
    """The six audit fields of the stored settings; the defaults read as created by system."""
    row = conn.execute(f"SELECT {', '.join(AUDIT_COLUMNS)} FROM security_settings WHERE id = 1").fetchone()
    if row is None:
        return {c: SYSTEM_USERNAME if c.endswith("_by") else None for c in AUDIT_COLUMNS}
    return row if isinstance(row, dict) else dict(zip(AUDIT_COLUMNS, row))


def save_security_settings(conn: Connection, settings: SecuritySettings, now: datetime) -> None:
    values = settings.as_dict()
    conn.execute(
        f"""
        INSERT INTO security_settings (id, {', '.join(COLUMNS)}, updated_at)
        VALUES (1, {', '.join('%s' for _ in COLUMNS)}, %s)
        ON CONFLICT (id) DO UPDATE SET
          {', '.join(f'{c} = EXCLUDED.{c}' for c in COLUMNS)}, updated_at = EXCLUDED.updated_at
        """,
        (*(values[c] for c in COLUMNS), now),
    )
