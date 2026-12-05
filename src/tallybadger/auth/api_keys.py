"""API key secrets: ``tb_<key id>_<43-char base64url of 32 random bytes>`` (#328).

The key id names the row to look up; only the SHA-256 of the whole secret is stored.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass

SECRET_PATTERN = re.compile(r"^tb_([0-9a-f]{16})_([A-Za-z0-9_-]{43})$")
SECRET_FORMAT = "tb_<16 hex digits>_<43 base64url characters>"


class ApiKeySecretError(ValueError):
    """The text is not an API key secret."""


@dataclass(frozen=True)
class ApiKeySecret:
    key_id: str
    secret: str

    @property
    def hash(self) -> bytes:
        return hashlib.sha256(self.secret.encode()).digest()

    def matches(self, stored_hash: bytes) -> bool:
        """Constant-time comparison against a stored SHA-256 hash."""
        return hmac.compare_digest(self.hash, bytes(stored_hash))


def new_secret() -> ApiKeySecret:
    key_id = secrets.token_hex(8)
    random_part = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    return parse_secret(f"tb_{key_id}_{random_part}")


def parse_secret(text: str) -> ApiKeySecret:
    match = SECRET_PATTERN.fullmatch(text.strip())
    if match is None:
        raise ApiKeySecretError(f"Not an API key: expected {SECRET_FORMAT}.")
    return ApiKeySecret(match.group(1), match.group(0))


def effective_permissions(key_permissions, role_permissions) -> frozenset[str]:
    """What an API key may do on a request: its own Permissions that its owner's current Role also grants."""
    return frozenset(key_permissions) & frozenset(role_permissions)
