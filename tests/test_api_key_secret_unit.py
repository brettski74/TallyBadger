"""API key secret format and parsing (#328), and the key × Role intersection (#333)."""

from __future__ import annotations

import hashlib

import pytest

from tallybadger.auth.api_keys import ApiKeySecretError, effective_permissions, new_secret, parse_secret

KNOWN = "tb_0123456789abcdef_" + "A" * 42 + "Q"


def test_new_secrets_have_the_documented_format_and_differ() -> None:
    first, second = new_secret(), new_secret()
    for key in (first, second):
        prefix, key_id, random_part = key.secret.split("_", 2)
        assert prefix == "tb"
        assert len(key_id) == 16 and int(key_id, 16) >= 0
        assert len(random_part) == 43
        assert key.key_id == key_id
    assert first.secret != second.secret and first.key_id != second.key_id


def test_parse_reads_the_key_id_and_hashes_the_whole_secret() -> None:
    key = parse_secret(f"  {KNOWN}\n")
    assert key.key_id == "0123456789abcdef"
    assert key.hash == hashlib.sha256(KNOWN.encode()).digest()
    assert key.matches(hashlib.sha256(KNOWN.encode()).digest())
    assert not key.matches(hashlib.sha256(b"something else").digest())


def test_random_part_may_contain_underscores() -> None:
    assert parse_secret("tb_0123456789abcdef_" + "_" * 43).key_id == "0123456789abcdef"


@pytest.mark.parametrize("text", [
    "", "tb_", KNOWN[:-1], KNOWN + "A", KNOWN.replace("tb_", "tk_"),
    "tb_0123456789ABCDEF_" + "A" * 43, "tb_0123456789abcde_" + "A" * 44, KNOWN.replace("A", "+", 1),
])
def test_parse_rejects_anything_else(text: str) -> None:
    with pytest.raises(ApiKeySecretError, match="Not an API key"):
        parse_secret(text)


def test_effective_permissions_are_the_key_and_role_intersection() -> None:
    key = {"accounts:read", "journal-entries:create", "backup:export"}
    role = {"accounts:read", "journal-entries:create", "journal-entries:read"}
    assert effective_permissions(key, role) == frozenset({"accounts:read", "journal-entries:create"})
    assert effective_permissions(key, set()) == frozenset()
    assert effective_permissions(set(), role) == frozenset()
