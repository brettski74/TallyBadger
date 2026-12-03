"""Password hashing (Argon2id, argon2-cffi defaults) and the minimum password policy."""

from __future__ import annotations

import re

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 1024
USERNAME_PATTERN = re.compile(r"^[a-z0-9._-]{3,32}$")

_hasher = PasswordHasher()
_DUMMY_HASH = _hasher.hash("tallybadger dummy password for timing")


class PasswordPolicyError(ValueError):
    """The password does not meet the policy."""


class UsernameError(ValueError):
    """The username is not valid."""


def normalize_username(raw: str) -> str:
    """Return the lowercased username or raise UsernameError."""
    username = raw.strip().lower()
    if not USERNAME_PATTERN.fullmatch(username):
        raise UsernameError(
            f"Invalid username {raw!r}: use 3-32 characters from a-z, 0-9, '.', '_' and '-'."
        )
    return username


def check_password_policy(password: str) -> None:
    """Raise PasswordPolicyError when the password breaks the policy."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters (got {len(password)})."
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"Password must be at most {MAX_PASSWORD_LENGTH} characters (got {len(password)})."
        )


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Check a password; with no hash, spend the same time and fail."""
    if len(password) > MAX_PASSWORD_LENGTH:
        return False
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)
