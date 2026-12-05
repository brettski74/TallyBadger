"""Unit tests for the deployed backup runner (tallybadger-backup)."""

from __future__ import annotations

import gzip
import os
import ssl
import tarfile
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from typing import Callable

import pytest

from tallybadger import tls
from tallybadger.backup.runner import (
    DEFAULT_BACKUP_TIME,
    BackupRunnerError,
    find_latest_snapshot,
    main,
    parse_backup_time,
    parse_retention_days,
    prune_expired_snapshots,
    run_backup_once,
    run_daemon,
    seconds_until_next_run,
    take_snapshot,
)


def _make_fake_targz() -> bytes:
    buf = BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
        with tarfile.open(fileobj=gz, mode="w") as tar:
            payload = b'{"export_type":"complete"}\n'
            info = tarfile.TarInfo(name="metadata.json")
            info.size = len(payload)
            tar.addfile(info, BytesIO(payload))
    return buf.getvalue()


API_KEY = "tb_0123456789abcdef_" + "k" * 43


class _StubServer:
    def __init__(self, handler: Callable[[BaseHTTPRequestHandler], None], tls_dir: Path | None = None) -> None:
        self.requests: list[tuple[str, str]] = []
        self.authorization: list[str | None] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                outer.requests.append(("POST", self.path))
                outer.authorization.append(self.headers.get("Authorization"))
                handler(self)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._scheme = "http"
        if tls_dir is not None:
            tls.ensure_certificate(tls_dir, ["app"])
            context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            context.load_cert_chain(tls_dir / "cert.pem", tls_dir / "key.pem")
            self._server.socket = context.wrap_socket(self._server.socket, server_side=True)
            self._scheme = "https"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address
        return f"{self._scheme}://{host}:{port}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)

    def __enter__(self) -> _StubServer:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def test_take_snapshot_streams_complete_archive_to_backup_dir(tmp_path: Path) -> None:
    archive_bytes = _make_fake_targz()

    def handle(req: BaseHTTPRequestHandler) -> None:
        req.send_response(200)
        req.send_header("Content-Type", "application/gzip")
        req.send_header("Content-Length", str(len(archive_bytes)))
        req.end_headers()
        req.wfile.write(archive_bytes)

    fixed_now = datetime(2026, 11, 30, 2, 0, 5, tzinfo=timezone.utc)
    with _StubServer(handle) as server:
        created = take_snapshot(server.base_url, tmp_path, api_key=API_KEY, now=fixed_now)

    assert server.requests == [("POST", "/backup/export?export_type=complete")]
    assert server.authorization == [f"Bearer {API_KEY}"]
    assert created.parent == tmp_path
    assert created.name == "tallybadger-complete-20261130-020005.tar.gz"
    assert created.read_bytes() == archive_bytes
    assert list(tmp_path.iterdir()) == [created]


def test_take_snapshot_uses_https_without_verifying_the_instance_certificate(tmp_path: Path) -> None:
    archive_bytes = _make_fake_targz()

    def handle(req: BaseHTTPRequestHandler) -> None:
        req.send_response(200)
        req.send_header("Content-Length", str(len(archive_bytes)))
        req.end_headers()
        req.wfile.write(archive_bytes)

    backups = tmp_path / "backups"
    backups.mkdir()
    with _StubServer(handle, tls_dir=tmp_path / "tls") as server:
        assert server.base_url.startswith("https://")
        created = take_snapshot(server.base_url, backups, api_key=API_KEY)

    assert created.read_bytes() == archive_bytes


def test_take_snapshot_cleans_up_temp_file_on_http_error(tmp_path: Path) -> None:
    def handle(req: BaseHTTPRequestHandler) -> None:
        body = b'{"detail":"database down"}'
        req.send_response(500)
        req.send_header("Content-Type", "application/json")
        req.send_header("Content-Length", str(len(body)))
        req.end_headers()
        req.wfile.write(body)

    with _StubServer(handle) as server:
        with pytest.raises(BackupRunnerError, match="500"):
            take_snapshot(server.base_url, tmp_path, api_key=API_KEY)

    assert list(tmp_path.iterdir()) == []


def test_take_snapshot_rejects_non_gzip_response_and_leaves_no_file(tmp_path: Path) -> None:
    def handle(req: BaseHTTPRequestHandler) -> None:
        body = b"not a gzip archive"
        req.send_response(200)
        req.send_header("Content-Type", "text/plain")
        req.send_header("Content-Length", str(len(body)))
        req.end_headers()
        req.wfile.write(body)

    with _StubServer(handle) as server:
        with pytest.raises(BackupRunnerError, match="gzip"):
            take_snapshot(server.base_url, tmp_path, api_key=API_KEY)

    assert list(tmp_path.iterdir()) == []


def test_take_snapshot_disambiguates_same_second_filename(tmp_path: Path) -> None:
    archive_bytes = _make_fake_targz()

    def handle(req: BaseHTTPRequestHandler) -> None:
        req.send_response(200)
        req.send_header("Content-Type", "application/gzip")
        req.send_header("Content-Length", str(len(archive_bytes)))
        req.end_headers()
        req.wfile.write(archive_bytes)

    fixed_now = datetime(2026, 11, 30, 2, 0, 5, tzinfo=timezone.utc)
    with _StubServer(handle) as server:
        first = take_snapshot(server.base_url, tmp_path, api_key=API_KEY, now=fixed_now)
        second = take_snapshot(server.base_url, tmp_path, api_key=API_KEY, now=fixed_now)

    assert first.name == "tallybadger-complete-20261130-020005.tar.gz"
    assert second.name == "tallybadger-complete-20261130-020005-1.tar.gz"
    assert first.exists() and second.exists()


def test_prune_expired_snapshots_deletes_only_expired_complete_snapshots(tmp_path: Path) -> None:
    now_ts = time.time()
    expired = tmp_path / "tallybadger-complete-20200101-020000.tar.gz"
    fresh = tmp_path / "tallybadger-complete-20261129-020000.tar.gz"
    unrelated = tmp_path / "keep-me-forever.tar.gz"
    subdir = tmp_path / "tallybadger-complete-dir.tar.gz"

    for path in (expired, fresh, unrelated):
        path.write_bytes(b"placeholder")
    subdir.mkdir()

    old_mtime = now_ts - (31 * 86400)
    recent_mtime = now_ts - (5 * 86400)
    os.utime(expired, (old_mtime, old_mtime))
    os.utime(unrelated, (old_mtime, old_mtime))
    os.utime(fresh, (recent_mtime, recent_mtime))

    pruned = prune_expired_snapshots(tmp_path, retention_days=30, now=now_ts)

    assert pruned == [expired]
    assert not expired.exists()
    assert fresh.exists()
    assert unrelated.exists()
    assert subdir.is_dir()


def test_run_backup_once_does_not_prune_when_export_fails(tmp_path: Path) -> None:
    expired = tmp_path / "tallybadger-complete-20200101-020000.tar.gz"
    expired.write_bytes(b"old")
    old_mtime = time.time() - (60 * 86400)
    os.utime(expired, (old_mtime, old_mtime))

    def handle(req: BaseHTTPRequestHandler) -> None:
        req.send_response(503)
        req.end_headers()

    with _StubServer(handle) as server:
        with pytest.raises(BackupRunnerError):
            run_backup_once(server.base_url, tmp_path, retention_days=30, api_key=API_KEY)

    assert expired.exists()


def test_run_backup_once_keeps_new_snapshot_even_with_zero_retention_days(tmp_path: Path) -> None:
    archive_bytes = _make_fake_targz()
    expired = tmp_path / "tallybadger-complete-20200101-020000.tar.gz"
    expired.write_bytes(b"old")
    old_mtime = time.time() - 10
    os.utime(expired, (old_mtime, old_mtime))

    def handle(req: BaseHTTPRequestHandler) -> None:
        req.send_response(200)
        req.send_header("Content-Type", "application/gzip")
        req.send_header("Content-Length", str(len(archive_bytes)))
        req.end_headers()
        req.wfile.write(archive_bytes)

    with _StubServer(handle) as server:
        created, pruned = run_backup_once(server.base_url, tmp_path, retention_days=0, api_key=API_KEY)

    assert created.exists()
    assert pruned == [expired]
    assert not expired.exists()


def test_find_latest_snapshot_returns_newest_matching_file(tmp_path: Path) -> None:
    assert find_latest_snapshot(tmp_path) is None
    assert find_latest_snapshot(tmp_path / "missing") is None

    older = tmp_path / "tallybadger-complete-20261128-020000.tar.gz"
    newer = tmp_path / "tallybadger-complete-20261129-020000.tar.gz"
    other = tmp_path / "notes.txt"
    for path in (older, newer, other):
        path.write_bytes(b"x")

    now_ts = time.time()
    os.utime(older, (now_ts - 200, now_ts - 200))
    os.utime(newer, (now_ts - 100, now_ts - 100))
    os.utime(other, (now_ts, now_ts))

    assert find_latest_snapshot(tmp_path) == newer


def test_parse_backup_time_and_seconds_until_next_run() -> None:
    assert DEFAULT_BACKUP_TIME == "03:00"
    assert parse_backup_time(DEFAULT_BACKUP_TIME) == (3, 0)
    assert parse_backup_time("23:59") == (23, 59)

    with pytest.raises(ValueError, match="25:00"):
        parse_backup_time("25:00")
    with pytest.raises(ValueError, match="bad"):
        parse_backup_time("bad")

    before = datetime(2026, 11, 30, 2, 30, 0, tzinfo=timezone.utc)
    assert seconds_until_next_run(before, 3, 0) == pytest.approx(1800.0)

    at_time = datetime(2026, 11, 30, 3, 0, 0, tzinfo=timezone.utc)
    assert seconds_until_next_run(at_time, 3, 0) == pytest.approx(86400.0)

    after = datetime(2026, 11, 30, 4, 0, 0, tzinfo=timezone.utc)
    assert seconds_until_next_run(after, 3, 0) == pytest.approx(23 * 3600.0)


def test_parse_retention_days_validates_non_negative_integer() -> None:
    assert parse_retention_days("30") == 30
    assert parse_retention_days("0") == 0

    with pytest.raises(ValueError, match="-5"):
        parse_retention_days("-5")
    with pytest.raises(ValueError, match="thirty"):
        parse_retention_days("thirty")


def test_cli_once_and_latest_subcommands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    archive_bytes = _make_fake_targz()

    def handle(req: BaseHTTPRequestHandler) -> None:
        req.send_response(200)
        req.send_header("Content-Type", "application/gzip")
        req.send_header("Content-Length", str(len(archive_bytes)))
        req.end_headers()
        req.wfile.write(archive_bytes)

    with _StubServer(handle) as server:
        monkeypatch.setenv("TALLYBADGER_BACKUP_API_URL", server.base_url)
        monkeypatch.setenv("TALLYBADGER_BACKUP_DIR", str(tmp_path))
        monkeypatch.setenv("TALLYBADGER_BACKUP_RETENTION_DAYS", "30")
        monkeypatch.setenv("TALLYBADGER_SERVICE_API_KEY", API_KEY)

        assert main(["latest"]) == 0
        assert capsys.readouterr().out.strip() == "none"

        assert main(["once"]) == 0
        out = capsys.readouterr().out.strip()
        assert "tallybadger-complete-" in out

        assert main(["latest"]) == 0
        latest = capsys.readouterr().out.strip()
        assert latest.startswith("tallybadger-complete-")
        assert latest.endswith(".tar.gz")
        assert (tmp_path / latest).is_file()


def test_run_daemon_takes_scheduled_snapshot_prunes_and_exits_on_stop(tmp_path: Path) -> None:
    archive_bytes = _make_fake_targz()
    expired = tmp_path / "tallybadger-complete-20200101-020000.tar.gz"
    expired.write_bytes(b"old")
    old_mtime = time.time() - (60 * 86400)
    os.utime(expired, (old_mtime, old_mtime))

    stop_event = threading.Event()
    calls = 0

    def handle(req: BaseHTTPRequestHandler) -> None:
        nonlocal calls
        calls += 1
        req.send_response(200)
        req.send_header("Content-Type", "application/gzip")
        req.send_header("Content-Length", str(len(archive_bytes)))
        req.end_headers()
        req.wfile.write(archive_bytes)

    def now_fn() -> datetime:
        if calls >= 1:
            stop_event.set()
        return datetime(2026, 11, 30, 2, 59, 59, 950_000, tzinfo=timezone.utc)

    with _StubServer(handle) as server:
        run_daemon(
            server.base_url,
            tmp_path,
            retention_days=30,
            backup_time=(3, 0),
            api_key=API_KEY,
            stop_event=stop_event,
            now_fn=now_fn,
        )

    assert calls == 1
    assert not expired.exists()
    snapshots = list(tmp_path.glob("tallybadger-complete-*.tar.gz"))
    assert len(snapshots) == 1



def test_take_snapshot_without_a_service_api_key_reports_it_and_sends_nothing(tmp_path: Path) -> None:
    def handle(req: BaseHTTPRequestHandler) -> None:
        raise AssertionError("no request expected")

    with _StubServer(handle) as server:
        with pytest.raises(BackupRunnerError, match="no service API key"):
            take_snapshot(server.base_url, tmp_path, api_key="")

    assert server.requests == []
    assert list(tmp_path.iterdir()) == []


def test_cli_once_without_a_service_api_key_exits_with_the_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("TALLYBADGER_BACKUP_API_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("TALLYBADGER_BACKUP_DIR", str(tmp_path))
    monkeypatch.delenv("TALLYBADGER_SERVICE_API_KEY", raising=False)

    assert main(["once"]) == 1
    assert "no service API key" in capsys.readouterr().err


def test_take_snapshot_reports_a_refused_api_key(tmp_path: Path) -> None:
    def handle(req: BaseHTTPRequestHandler) -> None:
        body = b'{"detail": "Invalid API key: unknown, revoked or expired."}'
        req.send_response(401)
        req.send_header("Content-Length", str(len(body)))
        req.end_headers()
        req.wfile.write(body)

    with _StubServer(handle) as server:
        with pytest.raises(BackupRunnerError, match="401.*Invalid API key"):
            take_snapshot(server.base_url, tmp_path, api_key=API_KEY)
