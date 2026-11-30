import os
import time
from pathlib import Path
from types import SimpleNamespace

from tallybadger import tbad


def test_read_pid_handles_missing_and_invalid(tmp_path: Path) -> None:
    missing = tmp_path / "missing.pid"
    assert tbad.read_pid(missing) is None

    invalid = tmp_path / "invalid.pid"
    invalid.write_text("not-a-pid", encoding="utf-8")
    assert tbad.read_pid(invalid) is None


def test_read_pid_returns_integer(tmp_path: Path) -> None:
    pid_file = tmp_path / "api.pid"
    pid_file.write_text("4242", encoding="utf-8")
    assert tbad.read_pid(pid_file) == 4242


def test_load_config_honors_environment(monkeypatch) -> None:
    monkeypatch.setenv("TBAD_API_CMD", "custom-api")
    monkeypatch.setenv("TBAD_FRONTEND_CMD", "custom-frontend")
    monkeypatch.setenv("TBAD_RUN_DIR", "tmp/run")
    monkeypatch.setenv("TBAD_LOG_DIR", "tmp/logs")

    config = tbad.load_config()

    assert config.api_cmd == "custom-api"
    assert config.frontend_cmd == "custom-frontend"
    assert str(config.run_dir) == "tmp/run"
    assert str(config.log_dir) == "tmp/logs"


def test_ensure_running_starts_process_and_writes_pid(
    tmp_path: Path, monkeypatch
) -> None:
    config = tbad.TbadConfig(
        run_dir=tmp_path / "run",
        log_dir=tmp_path / "logs",
        api_cmd="api",
        frontend_cmd="frontend",
        db_up_cmd="db-up",
        db_down_cmd="db-down",
        db_status_cmd="db-status",
        db_logs_cmd="db-logs",
    )
    fake_process = SimpleNamespace(pid=4242)
    monkeypatch.setattr(tbad.subprocess, "Popen", lambda *args, **kwargs: fake_process)

    tbad.ensure_running("api", "echo hello", config)

    assert (config.run_dir / "api.pid").read_text(encoding="utf-8") == "4242"
    assert (config.log_dir / "api.log").exists()


def test_ensure_running_is_idempotent_when_pid_is_alive(
    tmp_path: Path, monkeypatch
) -> None:
    config = tbad.TbadConfig(
        run_dir=tmp_path / "run",
        log_dir=tmp_path / "logs",
        api_cmd="api",
        frontend_cmd="frontend",
        db_up_cmd="db-up",
        db_down_cmd="db-down",
        db_status_cmd="db-status",
        db_logs_cmd="db-logs",
    )
    config.run_dir.mkdir(parents=True, exist_ok=True)
    (config.run_dir / "api.pid").write_text("7777", encoding="utf-8")
    monkeypatch.setattr(tbad, "is_pid_running", lambda pid: pid == 7777)

    def should_not_run(*_args, **_kwargs):
        raise AssertionError("Popen should not be called for already-running service")

    monkeypatch.setattr(tbad.subprocess, "Popen", should_not_run)
    tbad.ensure_running("api", "echo hello", config)


def test_stop_service_cleans_stale_pid_file(tmp_path: Path, monkeypatch) -> None:
    config = tbad.TbadConfig(
        run_dir=tmp_path / "run",
        log_dir=tmp_path / "logs",
        api_cmd="api",
        frontend_cmd="frontend",
        db_up_cmd="db-up",
        db_down_cmd="db-down",
        db_status_cmd="db-status",
        db_logs_cmd="db-logs",
    )
    config.run_dir.mkdir(parents=True, exist_ok=True)
    pid_path = config.run_dir / "api.pid"
    pid_path.write_text("1234", encoding="utf-8")
    monkeypatch.setattr(tbad, "is_pid_running", lambda _pid: False)

    tbad.stop_service("api", config)

    assert not pid_path.exists()


def test_command_up_starts_db_then_services(tmp_path: Path, monkeypatch) -> None:
    config = tbad.TbadConfig(
        run_dir=tmp_path / "run",
        log_dir=tmp_path / "logs",
        api_cmd="api-cmd",
        frontend_cmd="frontend-cmd",
        db_up_cmd="db-up",
        db_down_cmd="db-down",
        db_status_cmd="db-status",
        db_logs_cmd="db-logs",
    )
    starts: list[tuple[str, str]] = []

    monkeypatch.setattr(
        tbad,
        "run_command",
        lambda _cmd: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        tbad,
        "ensure_running",
        lambda service, command, _cfg: starts.append((service, command)),
    )

    assert tbad.command_up(config) == 0
    assert starts == [("api", "api-cmd"), ("frontend", "frontend-cmd")]


def test_command_up_returns_error_when_db_start_fails(tmp_path: Path, monkeypatch) -> None:
    config = tbad.TbadConfig(
        run_dir=tmp_path / "run",
        log_dir=tmp_path / "logs",
        api_cmd="api-cmd",
        frontend_cmd="frontend-cmd",
        db_up_cmd="db-up",
        db_down_cmd="db-down",
        db_status_cmd="db-status",
        db_logs_cmd="db-logs",
    )

    monkeypatch.setattr(
        tbad,
        "run_command",
        lambda _cmd: SimpleNamespace(returncode=9, stdout="", stderr="boom"),
    )

    assert tbad.command_up(config) == 9


def test_load_config_uses_configured_ports(monkeypatch) -> None:
    monkeypatch.delenv("TBAD_API_CMD", raising=False)
    monkeypatch.delenv("TBAD_FRONTEND_CMD", raising=False)
    monkeypatch.setenv("TALLYBADGER_PORT", "8091")
    monkeypatch.setenv("TALLYBADGER_FRONTEND_PORT", "5191")

    config = tbad.load_config()

    assert config.api_cmd.endswith("--port 8091")
    assert config.frontend_cmd.endswith("--port 5191")


def test_load_config_reads_ports_from_dotenv(tmp_path: Path, monkeypatch) -> None:
    for name in ("TBAD_API_CMD", "TBAD_FRONTEND_CMD", "TALLYBADGER_PORT", "TALLYBADGER_FRONTEND_PORT"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text("TALLYBADGER_PORT=8092\nTALLYBADGER_FRONTEND_PORT=5192\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    config = tbad.load_config()

    assert config.api_cmd.endswith("--port 8092")
    assert config.frontend_cmd.endswith("--port 5192")


def test_stop_service_stops_child_processes(tmp_path: Path) -> None:
    config = tbad.TbadConfig(
        run_dir=tmp_path / "run",
        log_dir=tmp_path / "logs",
        api_cmd="api",
        frontend_cmd="frontend",
        db_up_cmd="db-up",
        db_down_cmd="db-down",
        db_status_cmd="db-status",
        db_logs_cmd="db-logs",
    )
    child_pid_file = tmp_path / "child.pid"
    tbad.ensure_running(
        "frontend",
        f"sh -c 'sleep 60 & echo $! > {child_pid_file}; wait'",
        config,
    )
    for _ in range(50):
        if child_pid_file.exists() and child_pid_file.read_text().strip():
            break
        time.sleep(0.1)
    child_pid = int(child_pid_file.read_text())

    tbad.stop_service("frontend", config)

    for _ in range(20):
        if not tbad.is_pid_running(child_pid):
            break
        time.sleep(0.1)
    assert not tbad.is_pid_running(child_pid)


def test_ensure_running_detaches_service_from_terminal_input(tmp_path: Path) -> None:
    config = tbad.TbadConfig(
        run_dir=tmp_path / "run",
        log_dir=tmp_path / "logs",
        api_cmd="api",
        frontend_cmd="frontend",
        db_up_cmd="db-up",
        db_down_cmd="db-down",
        db_status_cmd="db-status",
        db_logs_cmd="db-logs",
    )
    stdin_file = tmp_path / "stdin.txt"

    # Stand in for the user's terminal: give this process a real stdin the service could inherit.
    read_end, write_end = os.pipe()
    saved_stdin = os.dup(0)
    os.dup2(read_end, 0)
    try:
        tbad.ensure_running("api", f"sh -c 'readlink /proc/self/fd/0 > {stdin_file}'", config)
    finally:
        os.dup2(saved_stdin, 0)
        for fd in (saved_stdin, read_end, write_end):
            os.close(fd)

    for _ in range(50):
        if stdin_file.exists() and stdin_file.read_text().strip():
            break
        time.sleep(0.1)
    assert stdin_file.read_text().strip() == "/dev/null"
