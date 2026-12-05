"""Password policy rules (#334): durations, attacker thresholds, history depth and rule order."""

from __future__ import annotations

from datetime import timedelta

import pytest

from tallybadger.auth.passwords import generate_temporary_password, hash_password
from tallybadger.auth.policy import (
    PasswordPolicy,
    check_password,
    parse_duration,
    crack_time_message,
    describe_duration,
    required_guesses,
)
from tallybadger.auth.security_settings import SecuritySettings, SecuritySettingsError

YEAR = 365.24219 * 86400
STRONG = "violet tractor 9 orbits quietly"


@pytest.mark.parametrize("text,seconds", [
    ("1s", 1), ("90s", 90), ("5m", 300), ("8h", 28800), ("7d", 604800),
    ("1y", 31556925.216), ("3y", 3 * 31556925.216), ("72h", 259200), ("365d", 31536000),
])
def test_durations_are_a_whole_number_and_a_unit(text, seconds) -> None:
    assert parse_duration(text) == pytest.approx(seconds)


@pytest.mark.parametrize("text", ["", "0s", "0y", "-1d", "1.5h", "1w", "h", "1 h", "1H", "3yy", "y3"])
def test_other_durations_are_rejected(text) -> None:
    with pytest.raises(ValueError, match="whole number above 0 followed by s, m, h, d or y"):
        parse_duration(text)


@pytest.mark.parametrize("attacker,rate", [
    ("script-kiddie", 100), ("identity-thief", 10_000), ("crime-ring", 1_000_000),
    ("government", 1_000_000_000), ("GOVERNMENT", 1_000_000_000), ("Identity-Thief", 10_000),
])
def test_attacker_rates_match_case_insensitively(attacker, rate) -> None:
    assert required_guesses(attacker, "1s") == rate


def test_unknown_attacker_is_rejected() -> None:
    with pytest.raises(ValueError, match="Unknown attacker 'nsa'"):
        required_guesses("nsa", "1y")


def test_default_policy_requires_9_47e11_guesses() -> None:
    assert required_guesses("identity-thief", "3y") == pytest.approx(9.47e11, rel=1e-3)
    assert PasswordPolicy().required_guesses == pytest.approx(10_000 * 3 * YEAR)


def test_a_password_passes_when_its_guesses_reach_the_threshold() -> None:
    weak_for_government = "correct horse battery"  # about 1.5e14 guesses
    assert check_password(weak_for_government, PasswordPolicy(), user_inputs=[]).acceptable
    strict = PasswordPolicy(attacker="government", crack_time="100y")
    result = check_password(weak_for_government, strict, user_inputs=[])
    assert not result.acceptable
    assert result.required_log10 == pytest.approx(18.499, abs=1e-3)
    assert result.failure.startswith("A government might crack that password in ")


@pytest.mark.parametrize("password", ["alice-tallybadger", "TallyBadger2026!", "Rental Books alice"])
def test_passwords_built_from_user_inputs_are_rejected(password) -> None:
    result = check_password(password, PasswordPolicy(), user_inputs=["alice", "Rental Books", "tallybadger"])
    assert not result.acceptable


def test_strength_uses_only_the_first_100_characters() -> None:
    long = "a" * 100 + STRONG
    assert not check_password(long, PasswordPolicy(), user_inputs=[]).acceptable


def test_history_depth_counts_the_current_password() -> None:
    older_first = ["first secret passphrase 1", "second secret passphrase 2", "third secret passphrase 3"]
    newest_first = [hash_password(p) for p in reversed(older_first)]
    policy = PasswordPolicy(history=2)
    for reused in older_first[1:]:
        result = check_password(reused, policy, user_inputs=[], history_hashes=newest_first)
        assert result.failure == "Password was used recently: choose one not among your last 2."
    assert check_password(older_first[0], policy, user_inputs=[], history_hashes=newest_first).acceptable


def test_history_of_zero_is_off() -> None:
    hashes = [hash_password(STRONG)]
    assert check_password(STRONG, PasswordPolicy(history=0), user_inputs=[], history_hashes=hashes).acceptable


def test_rules_run_length_then_history_then_strength() -> None:
    short_reused_weak = "aaaaaaa"
    hashes = [hash_password(short_reused_weak)]
    policy = PasswordPolicy(min_length=8)
    first = check_password(short_reused_weak, policy, user_inputs=[], history_hashes=hashes)
    assert first.failure == "Password must be at least 8 characters (got 7)."
    reused_weak = "aaaaaaaaaa"
    hashes = [hash_password(reused_weak)]
    second = check_password(reused_weak, policy, user_inputs=[], history_hashes=hashes)
    assert second.failure.startswith("Password was used recently")
    third = check_password("aaaaaaaaab", policy, user_inputs=[], history_hashes=hashes)
    assert third.failure.startswith("An identity thief might crack that password in ")


def test_overlong_passwords_fail_the_length_rule() -> None:
    result = check_password("x" * 1025, PasswordPolicy(), user_inputs=[])
    assert result.failure == "Password must be at most 1024 characters (got 1025)."


def test_feedback_carries_zxcvbn_warning_and_suggestions() -> None:
    result = check_password("qwertyuiopasdf", PasswordPolicy(), user_inputs=[])
    assert not result.acceptable
    assert result.warning
    assert result.suggestions
    assert result.guesses_log10 < result.required_log10


def test_security_settings_default_to_the_spec() -> None:
    settings = SecuritySettings().validated()
    assert settings.as_dict() == {
        "password_min_length": 12, "password_history": 3, "password_attacker": "identity-thief",
        "password_crack_time": "3y", "session_idle_timeout": "8h", "session_max_lifetime": "7d",
    }
    assert settings.idle_timeout == timedelta(hours=8)
    assert settings.max_lifetime == timedelta(days=7)


@pytest.mark.parametrize("changes,message", [
    ({"password_min_length": 7}, "password_min_length must be a whole number from 8 to 128."),
    ({"password_min_length": 129}, "password_min_length must be a whole number from 8 to 128."),
    ({"password_history": -1}, "password_history must be a whole number from 0 to 24."),
    ({"password_history": 25}, "password_history must be a whole number from 0 to 24."),
    ({"password_attacker": "nsa"}, "Unknown attacker 'nsa'"),
    ({"password_crack_time": "3 years"}, "Invalid duration '3 years'"),
    ({"session_idle_timeout": "4m"}, "session_idle_timeout must be between 5m and 30d."),
    ({"session_idle_timeout": "31d", "session_max_lifetime": "40d"},
     "session_idle_timeout must be between 5m and 30d."),
    ({"session_idle_timeout": "2d", "session_max_lifetime": "1d"},
     "session_max_lifetime must be at least session_idle_timeout and at most 365d."),
    ({"session_max_lifetime": "366d"},
     "session_max_lifetime must be at least session_idle_timeout and at most 365d."),
    ({"session_max_lifetime": "1y"},
     "session_max_lifetime must be at least session_idle_timeout and at most 365d."),
])
def test_security_settings_reject_out_of_range_values(changes, message) -> None:
    with pytest.raises(SecuritySettingsError) as exc:
        SecuritySettings().updated(**changes)
    assert str(exc.value).startswith(message)


def test_security_settings_accept_the_range_edges() -> None:
    edges = SecuritySettings().updated(
        password_min_length=128, password_history=0, password_attacker="GOVERNMENT",
        session_idle_timeout="5m", session_max_lifetime="365d",
    )
    assert edges.password_attacker == "government"
    assert SecuritySettings().updated(session_idle_timeout="30d", session_max_lifetime="30d")


@pytest.mark.parametrize("length", [8, 16, 40])
def test_temporary_passwords_mix_uppercase_lowercase_and_digits(length) -> None:
    passwords = [generate_temporary_password(length) for _ in range(200)]
    for password in passwords:
        assert len(password) == length and password.isascii() and password.isalnum()
        assert any(c.isupper() for c in password)
        assert any(c.islower() for c in password)
        assert any(c.isdigit() for c in password)
    assert len(set(passwords)) == len(passwords)


@pytest.mark.parametrize("seconds,text", [
    (0.5, "less than a second"),
    (1, "1 second"),
    (90, "1.5 minutes"),
    (40 * 60, "40 minutes"),
    (86400, "1 day"),
    (2.5 * YEAR, "2.5 years"),
    (1234 * YEAR, "1,234 years"),
    (1e7 * YEAR, "more than a million years"),
])
def test_durations_read_in_the_largest_unit_that_fits(seconds, text) -> None:
    assert describe_duration(seconds) == text


def test_the_strength_message_gives_crack_time_for_the_attacker() -> None:
    assert crack_time_message(10_000 * 2.5 * YEAR, PasswordPolicy()) == (
        "An identity thief might crack that password in 2.5 years. We need 3 years."
    )
    assert crack_time_message(100 * 3600, PasswordPolicy(attacker="Script-Kiddie", crack_time="1d")) == (
        "A script kiddie might crack that password in 1 hour. We need 1 day."
    )


def test_acceptable_passwords_carry_the_strength_message_too() -> None:
    result = check_password("violet tractor 9 orbits", PasswordPolicy(), user_inputs=[])
    assert result.acceptable
    assert result.strength.startswith("An identity thief might crack that password in ")
    assert result.strength.endswith(" years. We need 3 years.")
