"""The password policy (#334): length, then history, then zxcvbn strength against an attacker.

A password passes the strength rule when zxcvbn's ``guesses`` reach the attacker's
guess rate times the crack time. The first rule that fails is reported.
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


@dataclass(frozen=True)
class PasswordCheck:
    """The outcome of the policy and the zxcvbn feedback for live UI hints."""

    failure: str | None
    guesses_log10: float
    required_log10: float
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
    failure = (
        _length_failure(password, policy)
        or _history_failure(password, policy, history_hashes)
        or _strength_failure(guesses, required)
    )
    return PasswordCheck(
        failure=failure,
        guesses_log10=math.log10(guesses) if guesses > 0 else 0.0,
        required_log10=math.log10(required),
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


def _strength_failure(guesses: float, required: float) -> str | None:
    if guesses >= required:
        return None
    return (
        f"Password is too easy to guess: about {guesses:.3g} guesses would find it, "
        f"and the policy needs {required:.3g}."
    )
