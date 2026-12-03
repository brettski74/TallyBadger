"""Scheduled and on-demand complete snapshot backup runner (#298)."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from tallybadger import tls

SNAPSHOT_PREFIX = "tallybadger-complete-"
SNAPSHOT_SUFFIX = ".tar.gz"
SNAPSHOT_GLOB = f"{SNAPSHOT_PREFIX}*{SNAPSHOT_SUFFIX}"
GZIP_MAGIC = b"\x1f\x8b"
DEFAULT_BACKUP_DIR = "/backups"
DEFAULT_RETENTION_DAYS = 30
DEFAULT_BACKUP_TIME = "03:00"
CHUNK_SIZE = 64 * 1024

SERVICE_API_KEY_ENV = "TALLYBADGER_SERVICE_API_KEY"


class BackupRunnerError(Exception):
    """Raised when a backup export or configuration check fails."""


def parse_backup_time(raw: str) -> tuple[int, int]:
    """Parse a 24-hour HH:MM local time string."""
    value = raw.strip()
    parts = value.split(":")
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        raise ValueError(f"Invalid backup time {raw!r}: expected HH:MM (00:00-23:59)")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Invalid backup time {raw!r}: expected HH:MM (00:00-23:59)")
    return hour, minute


def parse_retention_days(raw: str) -> int:
    """Parse a non-negative integer retention window in days."""
    value = raw.strip()
    try:
        days = int(value)
    except ValueError as exc:
        raise ValueError(
            f"Invalid backup retention days {raw!r}: expected a non-negative integer"
        ) from exc
    if days < 0:
        raise ValueError(
            f"Invalid backup retention days {raw!r}: expected a non-negative integer"
        )
    return days


def seconds_until_next_run(now: datetime, hour: int, minute: int) -> float:
    """Return positive seconds until the next local occurrence of hour:minute."""
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return (candidate - now).total_seconds()


def _unique_snapshot_path(backup_dir: Path, stamp: str) -> Path:
    base = backup_dir / f"{SNAPSHOT_PREFIX}{stamp}{SNAPSHOT_SUFFIX}"
    if not base.exists():
        return base
    counter = 1
    while True:
        candidate = backup_dir / f"{SNAPSHOT_PREFIX}{stamp}-{counter}{SNAPSHOT_SUFFIX}"
        if not candidate.exists():
            return candidate
        counter += 1


def take_snapshot(
    api_url: str,
    backup_dir: Path,
    *,
    api_key: str | None,
    timeout: float = 300.0,
    now: datetime | None = None,
) -> Path:
    """Stream a complete snapshot from the app API and atomically save it to backup_dir.

    ``api_key`` is the System API key, sent as ``Authorization: Bearer``.
    """
    if not api_key:
        raise BackupRunnerError(
            f"no service API key: set {SERVICE_API_KEY_ENV} in the Instance .env "
            "(tbad rotate-service-key creates one)"
        )
    backup_dir.mkdir(parents=True, exist_ok=True)
    export_url = f"{api_url.rstrip('/')}/backup/export?export_type=complete"
    request = Request(
        export_url, data=b"", method="POST", headers={"Authorization": f"Bearer {api_key}"}
    )

    tmp_fd, tmp_name = tempfile.mkstemp(prefix=".tallybadger-backup-", suffix=".tmp", dir=backup_dir)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "wb") as tmp_file:
            try:
                with urlopen(request, timeout=timeout, context=tls.client_context()) as response:
                    status_code = getattr(response, "status", 200)
                    if status_code != 200:
                        raise BackupRunnerError(
                            f"Snapshot export from {export_url} failed with HTTP {status_code}"
                        )
                    first_chunk = response.read(CHUNK_SIZE)
                    if not first_chunk:
                        raise BackupRunnerError(
                            f"Snapshot export from {export_url} returned an empty response"
                        )
                    if not first_chunk.startswith(GZIP_MAGIC):
                        raise BackupRunnerError(
                            f"Snapshot export from {export_url} did not return a gzip archive"
                        )
                    tmp_file.write(first_chunk)
                    while True:
                        chunk = response.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        tmp_file.write(chunk)
            except HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace").strip()
                msg = f"Snapshot export from {export_url} failed with HTTP {exc.code}"
                if detail:
                    msg = f"{msg}: {detail}"
                raise BackupRunnerError(msg) from exc
            except URLError as exc:
                raise BackupRunnerError(
                    f"Could not reach TallyBadger API at {export_url}: {exc.reason}"
                ) from exc

        os.chmod(tmp_path, 0o644)
        stamp_dt = now if now is not None else datetime.now().astimezone()
        final_path = _unique_snapshot_path(backup_dir, stamp_dt.strftime("%Y%m%d-%H%M%S"))
        os.replace(tmp_path, final_path)
        return final_path
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def prune_expired_snapshots(
    backup_dir: Path,
    retention_days: int,
    *,
    now: float | None = None,
    keep: Path | None = None,
) -> list[Path]:
    """Delete complete snapshots in backup_dir older than retention_days."""
    if not backup_dir.is_dir():
        return []
    now_ts = time.time() if now is None else now
    cutoff = now_ts - (retention_days * 86400)
    keep_resolved = keep.resolve() if keep is not None else None

    pruned: list[Path] = []
    for entry in sorted(backup_dir.glob(SNAPSHOT_GLOB)):
        if entry.is_symlink() or not entry.is_file():
            continue
        if keep_resolved is not None and entry.resolve() == keep_resolved:
            continue
        if entry.stat().st_mtime < cutoff:
            entry.unlink()
            pruned.append(entry)
    return pruned


def run_backup_once(
    api_url: str,
    backup_dir: Path,
    retention_days: int,
    *,
    api_key: str | None,
    timeout: float = 300.0,
    now: datetime | None = None,
) -> tuple[Path, list[Path]]:
    """Take a complete snapshot, then prune expired snapshots only if export succeeded."""
    created = take_snapshot(api_url, backup_dir, api_key=api_key, timeout=timeout, now=now)
    now_ts = now.timestamp() if now is not None else None
    pruned = prune_expired_snapshots(backup_dir, retention_days, now=now_ts, keep=created)
    return created, pruned


def find_latest_snapshot(backup_dir: Path) -> Path | None:
    """Return the newest complete snapshot in backup_dir, or None."""
    if not backup_dir.is_dir():
        return None
    candidates = [
        entry
        for entry in backup_dir.glob(SNAPSHOT_GLOB)
        if not entry.is_symlink() and entry.is_file()
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda path: (path.stat().st_mtime, path.name))


def run_daemon(
    api_url: str,
    backup_dir: Path,
    retention_days: int,
    backup_time: tuple[int, int],
    *,
    api_key: str | None,
    timeout: float = 300.0,
    stop_event: threading.Event | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> None:
    """Sleep until the nightly backup time, take a snapshot, prune old ones, and repeat."""
    event = stop_event if stop_event is not None else threading.Event()
    get_now = now_fn if now_fn is not None else lambda: datetime.now().astimezone()
    hour, minute = backup_time

    print(
        f"Backup service started: daily at {hour:02d}:{minute:02d} local time, "
        f"retention {retention_days} day(s).",
        flush=True,
    )
    if not api_key:
        print(
            f"Warning: no service API key ({SERVICE_API_KEY_ENV}); scheduled backups will fail.",
            file=sys.stderr,
            flush=True,
        )
    while not event.is_set():
        delay = seconds_until_next_run(get_now(), hour, minute)
        if event.wait(timeout=delay):
            break
        try:
            created, pruned = run_backup_once(
                api_url,
                backup_dir,
                retention_days,
                api_key=api_key,
                timeout=timeout,
            )
            print(
                f"Saved snapshot: {created.name} (pruned {len(pruned)} expired)",
                flush=True,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"Scheduled backup failed: {exc}", file=sys.stderr, flush=True)


def _install_signal_handlers(stop_event: threading.Event) -> None:
    def _handle_stop(_signum: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tallybadger-backup",
        description="Take and prune TallyBadger complete snapshot backups.",
    )
    parser.add_argument(
        "command",
        choices=("once", "daemon", "latest"),
        help="once: take a snapshot and prune; daemon: run nightly; latest: print newest filename",
    )
    args = parser.parse_args(argv)

    api_url = os.environ.get("TALLYBADGER_BACKUP_API_URL", "").strip() or tls.internal_url("app")
    api_key = os.environ.get(SERVICE_API_KEY_ENV, "").strip()
    backup_dir = Path(
        os.environ.get("TALLYBADGER_BACKUP_DIR", DEFAULT_BACKUP_DIR).strip() or DEFAULT_BACKUP_DIR
    )

    if args.command == "latest":
        latest = find_latest_snapshot(backup_dir)
        print(latest.name if latest is not None else "none")
        return 0

    try:
        retention_days = parse_retention_days(
            os.environ.get("TALLYBADGER_BACKUP_RETENTION_DAYS", str(DEFAULT_RETENTION_DAYS))
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.command == "once":
        try:
            created, pruned = run_backup_once(
                api_url, backup_dir, retention_days, api_key=api_key
            )
        except BackupRunnerError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(f"Saved snapshot: {created.name}")
        if pruned:
            print(f"Pruned {len(pruned)} expired snapshot(s).")
        return 0

    try:
        backup_time = parse_backup_time(
            os.environ.get("TALLYBADGER_BACKUP_TIME", DEFAULT_BACKUP_TIME)
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    stop_event = threading.Event()
    _install_signal_handlers(stop_event)
    run_daemon(
        api_url, backup_dir, retention_days, backup_time, api_key=api_key, stop_event=stop_event
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
