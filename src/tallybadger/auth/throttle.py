"""Login throttling: slow down password guessing without ever locking anyone out (#330).

Failed sign-ins are counted in this one app process, by lowercased username and
by client IP, independently. After ``THRESHOLD`` failures for either, each
further attempt must wait ``FIRST_DELAY``, doubling per further failure up to
``MAX_DELAY``. A success clears the username's count; restarting clears all.
Counts do not depend on whether the username exists.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

THRESHOLD = 5
FIRST_DELAY = timedelta(seconds=1)
MAX_DELAY = timedelta(minutes=15)


@dataclass
class _Failures:
    count: int = 0
    not_before: datetime | None = None


def delay_after(failures: int) -> timedelta:
    """How long the next attempt waits after this many failures."""
    if failures < THRESHOLD:
        return timedelta(0)
    doublings = failures - THRESHOLD
    if doublings >= 20:
        return MAX_DELAY
    return min(FIRST_DELAY * (2 ** doublings), MAX_DELAY)


class LoginThrottle:
    def __init__(self, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._by_key: dict[tuple[str, str], _Failures] = {}

    def wait_before_attempt(self, username: str, ip: str | None) -> timedelta:
        """Time left before this attempt may be checked; zero admits it.

        An admitted attempt past the threshold holds the next slot, so parallel
        guesses cannot all slip through when a delay ends.
        """
        now = self._clock()
        with self._lock:
            entries = [self._by_key.get(key) for key in _keys(username, ip)]
            waits = [e.not_before - now for e in entries if e and e.not_before and e.not_before > now]
            if waits:
                return max(waits)
            for entry in entries:
                if entry and entry.count >= THRESHOLD:
                    entry.not_before = now + delay_after(entry.count)
            return timedelta(0)

    def failed(self, username: str, ip: str | None) -> None:
        now = self._clock()
        with self._lock:
            for key in _keys(username, ip):
                entry = self._by_key.setdefault(key, _Failures())
                entry.count += 1
                entry.not_before = now + delay_after(entry.count) if entry.count >= THRESHOLD else None

    def succeeded(self, username: str) -> None:
        with self._lock:
            self._by_key.pop(("username", username), None)


def _keys(username: str, ip: str | None) -> list[tuple[str, str]]:
    keys = [("username", username)]
    if ip:
        keys.append(("ip", ip))
    return keys


login_throttle = LoginThrottle()
