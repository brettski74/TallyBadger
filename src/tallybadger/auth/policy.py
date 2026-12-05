"""The password policy (#334): length, then history, then zxcvbn strength against an attacker.

A password passes the strength rule when zxcvbn's ``guesses``, at the attacker's guess
rate, take at least the crack time. The first rule that fails is reported.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from zxcvbn import zxcvbn

from tallybadger.auth.passwords import MAX_PASSWORD_LENGTH, verify_password

YEAR_SECONDS = 365.24219 * 86400
UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "y": YEAR_SECONDS}
UNIT_NAMES = {"s": "second", "m": "minute", "h": "hour", "d": "day", "y": "year"}
DURATION_PATTERN = re.compile(r"^([0-9]+)([smhdy])$")

ATTACKER_RATES: dict[str, int] = {
    "script-kiddie": 100,
    "identity-thief": 10_000,
    "crime-ring": 1_000_000,
    "government": 1_000_000_000,
}
STRENGTH_INPUT_LIMIT = 100
INSTANCE_USER_INPUT = "tallybadger"


def parse_duration(text: str) -> float:
    """Seconds in a duration such as ``8h`` or ``3y`` (a year is 365.24219 days)."""
    match = DURATION_PATTERN.fullmatch(text)
    if match is None or int(match.group(1)) == 0:
        raise ValueError(
            f"Invalid duration {text!r}: use a whole number above 0 followed by s, m, h, d or y."
        )
    try:
        return int(match.group(1)) * UNIT_SECONDS[match.group(2)]
    except OverflowError as exc:
        raise ValueError(f"Duration {text!r} is too long.") from exc


def describe_duration(seconds: float) -> str:
    """``seconds`` in the largest unit that fits, e.g. ``2.5 years`` or ``40 minutes``."""
    if seconds < 1:
        return "less than a second"
    if seconds >= 1e6 * YEAR_SECONDS:
        return "more than a million years"
    unit = next(u for u in "ydhms" if seconds >= UNIT_SECONDS[u])
    value = seconds / UNIT_SECONDS[unit]
    text = f"{value:.1f}".removesuffix(".0") if value < 10 else f"{value:,.0f}"
    return f"{text} {UNIT_NAMES[unit]}{'' if text == '1' else 's'}"


def _describe_setting(crack_time: str) -> str:
    match = DURATION_PATTERN.fullmatch(crack_time)
    if match is None:
        return crack_time
    count, unit = int(match.group(1)), match.group(2)
    return f"{count:,} {UNIT_NAMES[unit]}{'' if count == 1 else 's'}"


def attacker_rate(attacker: str) -> int:
    """Guesses a second for a named attacker, matched case-insensitively."""
    try:
        return ATTACKER_RATES[attacker.lower()]
    except KeyError:
        names = ", ".join(ATTACKER_RATES)
        raise ValueError(f"Unknown attacker {attacker!r}: use one of {names}.") from None


def required_guesses(attacker: str, crack_time: str) -> float:
    return attacker_rate(attacker) * parse_duration(crack_time)


@dataclass(frozen=True)
class PasswordPolicy:
    min_length: int = 12
    history: int = 3
    attacker: str = "identity-thief"
    crack_time: str = "3y"

    @property
    def required_guesses(self) -> float:
        return required_guesses(self.attacker, self.crack_time)


def crack_time_message(guesses: float, policy: PasswordPolicy) -> str:
    """How long the policy's attacker might take to make ``guesses``, against the crack time needed."""
    attacker = policy.attacker.lower().replace("-", " ")
    article = "An" if attacker[0] in "aeiou" else "A"
    took = describe_duration(guesses / attacker_rate(policy.attacker))
    return f"{article} {attacker} might crack that password in {took}. We need {_describe_setting(policy.crack_time)}."


@dataclass(frozen=True)
class PasswordCheck:
    """The outcome of the policy and the zxcvbn feedback for live UI hints."""

    failure: str | None
    guesses_log10: float
    required_log10: float
    strength: str = ""
    warning: str = ""
    suggestions: list[str] = field(default_factory=list)

    @property
    def acceptable(self) -> bool:
        return self.failure is None


def check_password(
    password: str,
    policy: PasswordPolicy,
    *,
    user_inputs: Sequence[str],
    history_hashes: Sequence[str] = (),
) -> PasswordCheck:
    """Apply length → history → strength; ``history_hashes`` is newest first, current password included."""
    strength = zxcvbn(
        password[:STRENGTH_INPUT_LIMIT],
        user_inputs=[u for u in user_inputs if u],
        max_length=STRENGTH_INPUT_LIMIT,
    )
    guesses = float(strength["guesses"])
    required = policy.required_guesses
    feedback = strength["feedback"]
    message = crack_time_message(guesses, policy)
    failure = (
        _length_failure(password, policy)
        or _history_failure(password, policy, history_hashes)
        or (message if guesses < required else None)
    )
    return PasswordCheck(
        failure=failure,
        guesses_log10=math.log10(guesses) if guesses > 0 else 0.0,
        required_log10=math.log10(required),
        strength=message,
        warning=feedback.get("warning") or "",
        suggestions=list(feedback.get("suggestions") or []),
    )


def _length_failure(password: str, policy: PasswordPolicy) -> str | None:
    if len(password) < policy.min_length:
        return f"Password must be at least {policy.min_length} characters (got {len(password)})."
    if len(password) > MAX_PASSWORD_LENGTH:
        return f"Password must be at most {MAX_PASSWORD_LENGTH} characters (got {len(password)})."
    return None


def _history_failure(password: str, policy: PasswordPolicy, hashes: Sequence[str]) -> str | None:
    if policy.history <= 0:
        return None
    if any(verify_password(h, password) for h in hashes[: policy.history]):
        return f"Password was used recently: choose one not among your last {policy.history}."
    return None

