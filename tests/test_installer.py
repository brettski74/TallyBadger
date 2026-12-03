import os
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def stubs(tmp_path):
    bin_dir = tmp_path / "stubs"
    bin_dir.mkdir()
    for command, body in {
        "docker": """
printf '%s\\n' "$*" >> "$TEST_DOCKER_LOG"
case "$1" in
    create) echo fixture-container ;;
    cp) cp "$TEST_REPO/deploy/${2##*/}" "$3" ;;
    ps)
        case "$*" in
            *working_dir*) test -z "${TEST_DOCKER_DIRS-}" || printf '%s\\n' "$TEST_DOCKER_DIRS" ;;
        esac ;;
    compose)
        case "$*" in
            *"tallybadger-backup once"*) echo 'Saved snapshot: tallybadger-complete-20260101-000000.tar.gz' ;;
        esac ;;
esac
""",
        "curl": """
case "$*" in
    *https://api.github.com/repos/brettski74/TallyBadger/releases/latest)
        test -n "$TEST_RELEASE_TAG" || exit 22
        printf '{"tag_name": "%s"}\\n' "$TEST_RELEASE_TAG" ;;
    *) exit 1 ;;
esac
""",
        "ss": "printf '%s\\n' 'tcp LISTEN 0 50 127.0.0.1:9099 0.0.0.0:*'",
    }.items():
        stub = bin_dir / command
        stub.write_text(f"#!/bin/sh\n{body}\n")
        stub.chmod(0o755)
    return bin_dir


class Account:
    """One OS user account on the host: its own HOME, state registry and ~/.local/bin."""

    def __init__(self, home: Path, stubs: Path, docker_log: Path):
        self.home = home
        self.home.mkdir(parents=True, exist_ok=True)
        self.tbad_path = home / ".local" / "bin" / "tbad"
        self.registry = home / ".local" / "state" / "tallybadger" / "instances"
        self.docker_log = docker_log
        self.env = {
            **os.environ, "HOME": str(home), "TEST_REPO": str(ROOT),
            "TEST_DOCKER_LOG": str(docker_log), "TEST_DOCKER_DIRS": "",
            "PATH": f"{stubs}:{home / '.local' / 'bin'}:{os.environ['PATH']}",
        }
        self.env.pop("XDG_STATE_HOME", None)

    def install(self, *args, answers="", release_tag="20260101-1200", **env):
        return subprocess.run(
            ["sh", ROOT / "install.sh", *args], cwd=self.home,
            env={**self.env, "TEST_RELEASE_TAG": release_tag, **env},
            input=answers, text=True, capture_output=True,
        )

    def tbad(self, *args):
        self.docker_log.write_text("")
        return subprocess.run(
            [self.tbad_path, *args], cwd="/", env=self.env, text=True, capture_output=True,
        )

    def compose_calls(self):
        return [line for line in self.docker_log.read_text().splitlines() if line.startswith("compose ")]


@pytest.fixture
def accounts(tmp_path, stubs):
    docker_log = tmp_path / "docker.log"
    docker_log.write_text("")
    return lambda name: Account(tmp_path / "home" / name, stubs, docker_log)


@pytest.fixture
def owner(accounts):
    return accounts("owner")


def test_install_writes_tbad_that_manages_the_instance_from_anywhere(owner):
    result = owner.install("--yes")
    assert result.returncode == 0, result.stderr
    directory = owner.home / "tallybadger-uat"
    assert sorted(path.name for path in directory.iterdir()) == [".env", "backups", "compose.yml"]
    assert os.access(owner.tbad_path, os.X_OK)
    assert "  tbad status" in result.stdout

    compose = (f"compose --project-directory {directory} --env-file {directory}/.env "
               f"-f {directory}/compose.yml")
    for args, expected in [
        (["up"], [f"{compose} up -d --wait --wait-timeout 120"]),
        (["down"], [f"{compose} down"]),
        (["restart"], [f"{compose} down", f"{compose} up -d --wait --wait-timeout 120"]),
        (["logs"], [f"{compose} logs --tail 100"]),
        (["logs", "backup"], [f"{compose} logs --tail 100 backup"]),
        (["logs", "-f", "app"], [f"{compose} logs --tail 100 --follow app"]),
    ]:
        run = owner.tbad(*args)
        assert run.returncode == 0, (args, run.stderr)
        assert owner.compose_calls() == expected, args

    status = owner.tbad("status")
    assert status.returncode == 0, status.stderr
    for service in ("app", "db", "backup"):
        assert f"{service}: stopped" in status.stdout


@pytest.mark.parametrize("args,message", [
    (["logs", "api"], "Usage: tbad"),
    (["logs", "app", "db"], "Usage: tbad"),
    (["up", "now"], "Usage: tbad"),
    (["bogus"], "Usage: tbad"),
])
def test_tbad_rejects_unknown_commands_and_services(owner, args, message):
    assert owner.install("--yes").returncode == 0
    run = owner.tbad(*args)
    assert run.returncode == 2
    assert message in run.stderr
    assert owner.compose_calls() == []


def test_shipped_tbad_without_an_instance_directory_refuses_to_run(owner):
    run = subprocess.run(["sh", ROOT / "deploy" / "tbad", "status"], env=owner.env,
                         text=True, capture_output=True)
    assert run.returncode != 0
    assert "install.sh" in run.stderr


def test_install_defaults_skip_ports_used_or_claimed_by_other_accounts(accounts):
    first = accounts("first")
    result = first.install(answers="\n" * 9)
    assert result.returncode == 0, result.stderr
    assert "http://localhost:9100" in result.stdout
    assert "Image tag or reference [20260101-1200]" in result.stderr
    env = (first.home / "tallybadger-uat" / ".env").read_text()
    assert "TALLYBADGER_BASE_PORT=9100\n" in env
    assert "TALLYBADGER_INSTANCE_KIND=uat\n" in env
    assert "TALLYBADGER_IMAGE=ghcr.io/brettski74/tallybadger:20260101-1200\n" in env

    second = accounts("second")
    result = second.install(answers="\n" * 9, TEST_DOCKER_DIRS=str(first.home / "tallybadger-uat"))
    assert result.returncode == 0, result.stderr
    assert "http://localhost:9110" in result.stdout
    assert "TALLYBADGER_BASE_PORT=9110\n" in (second.home / "tallybadger-uat" / ".env").read_text()


def test_install_asks_for_image_without_a_release(owner):
    result = owner.install("--kind", "uat", "--name", "UAT", "--base-port", "9100",
                           "--dir", "uat", answers="pr-320\n" + "\n" * 4, release_tag="")
    assert result.returncode == 0, result.stderr
    assert "Image tag or reference: " in result.stderr
    env = (owner.home / "uat" / ".env").read_text()
    assert "TALLYBADGER_IMAGE=ghcr.io/brettski74/tallybadger:pr-320\n" in env


def test_install_requires_explicit_image_with_yes_without_a_release(owner):
    result = owner.install("--yes", release_tag="")
    assert result.returncode != 0
    assert "specify --image" in result.stderr
    assert not (owner.home / "tallybadger-uat").exists()
    assert not owner.tbad_path.exists()

    result = owner.install("--yes", "--image", "pr-320", release_tag="")
    assert result.returncode == 0, result.stderr
    env = (owner.home / "tallybadger-uat" / ".env").read_text()
    assert "TALLYBADGER_IMAGE=ghcr.io/brettski74/tallybadger:pr-320\n" in env


def test_second_install_in_the_same_account_is_refused(owner):
    first = owner.install("--kind", "prod", "--name", "Real books", "--dir", "books", "--yes")
    assert first.returncode == 0, first.stderr
    directory = owner.home / "books"
    tbad_before = owner.tbad_path.read_text()

    second = owner.install("--kind", "uat", "--dir", "other", "--yes")
    assert second.returncode != 0
    assert f"already has an Instance at {directory}" in second.stderr
    assert "separate user account" in second.stderr
    assert not (owner.home / "other").exists()
    assert owner.tbad_path.read_text() == tbad_before


def test_install_refuses_when_tbad_points_at_an_existing_instance(owner):
    assert owner.install("--dir", "books", "--yes").returncode == 0
    owner.registry.unlink()

    second = owner.install("--dir", "other", "--yes")
    assert second.returncode != 0
    assert f"already has an Instance at {owner.home / 'books'}" in second.stderr


def test_install_replaces_an_instance_whose_directory_was_removed(owner):
    assert owner.install("--dir", "books", "--yes").returncode == 0
    subprocess.run(["rm", "-rf", owner.home / "books"], check=True)

    again = owner.install("--dir", "fresh", "--yes")
    assert again.returncode == 0, again.stderr
    run = owner.tbad("down")
    assert run.returncode == 0, run.stderr
    assert f"--project-directory {owner.home / 'fresh'} " in owner.compose_calls()[0]


def test_install_refuses_to_replace_an_unrelated_tbad(owner):
    owner.tbad_path.parent.mkdir(parents=True)
    owner.tbad_path.write_text("#!/bin/sh\necho mine\n")
    result = owner.install("--yes")
    assert result.returncode != 0
    assert str(owner.tbad_path) in result.stderr
    assert owner.tbad_path.read_text() == "#!/bin/sh\necho mine\n"
    assert not (owner.home / "tallybadger-uat").exists()


@pytest.mark.parametrize("on_path", [True, False])
def test_install_warns_only_when_local_bin_is_not_on_path(owner, on_path):
    local_bin = str(owner.home / ".local" / "bin")
    path = owner.env["PATH"]
    if not on_path:
        path = ":".join(entry for entry in path.split(":") if entry != local_bin)
    result = owner.install("--yes", PATH=path)
    assert result.returncode == 0, result.stderr
    warned = "~/.local/bin is not on your PATH" in result.stderr
    assert warned is not on_path
    if warned:
        assert "login scripts" in result.stderr


def test_install_refuses_to_overwrite_an_existing_directory(accounts):
    owner = accounts("owner")
    directory = owner.home / "custom-prod"
    args = ("--kind", "prod", "--name", "Real books", "--dir", str(directory), "--base-port", "9200", "--yes")
    result = owner.install(*args)
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    env_path = directory / ".env"
    original = env_path.read_text()
    assert "TALLYBADGER_INSTANCE_KIND=prod\n" in original
    assert "TALLYBADGER_BASE_PORT=9200\n" in original

    refusal = accounts("other").install(*args)
    assert refusal.returncode != 0
    assert "tbad upgrade" in refusal.stderr
    assert env_path.read_text() == original


def test_upgrade_refreshes_compose_file_and_tbad(owner):
    assert owner.install("--yes").returncode == 0
    directory = owner.home / "tallybadger-uat"
    owner.tbad_path.write_text(owner.tbad_path.read_text() + "# old release\n")
    (directory / "compose.yml").write_text("# old release\n")

    upgrade = owner.tbad("upgrade", "pr-2")
    assert upgrade.returncode == 0, upgrade.stderr
    assert "Saved snapshot: tallybadger-complete-20260101-000000.tar.gz" in upgrade.stdout
    assert "TALLYBADGER_IMAGE=ghcr.io/brettski74/tallybadger:pr-2\n" in (directory / ".env").read_text()
    assert (directory / "compose.yml").read_text() == (ROOT / "deploy" / "compose.yml").read_text()
    assert "# old release" not in owner.tbad_path.read_text()
    assert not list(directory.glob(".deploy.*"))
    assert sorted(path.name for path in owner.tbad_path.parent.iterdir()) == ["tbad"]

    run = owner.tbad("down")
    assert run.returncode == 0, run.stderr
    assert f"--project-directory {directory} " in owner.compose_calls()[0]


@pytest.mark.parametrize("tag", ["pr-1", "ghcr.io/brettski74/tallybadger:pr-1"])
def test_prod_upgrade_rejects_non_release_without_changing_instance(owner, tag):
    result = owner.install("--kind", "prod", "--yes")
    assert result.returncode == 0, result.stderr
    env_path = owner.home / "tallybadger-prod" / ".env"
    original = env_path.read_text()

    upgrade = owner.tbad("upgrade", tag)

    assert upgrade.returncode != 0
    assert "Prod requires a Release image tag (YYYYMMDD-HHMM)." in upgrade.stderr
    assert env_path.read_text() == original


@pytest.mark.parametrize("flag,message", [
    ("--bogus", "Unknown option"),
    ("--base-port", "needs a value"),
])
def test_install_reports_invalid_flags(owner, flag, message):
    result = owner.install("--yes", flag)
    assert result.returncode != 0
    assert message in result.stderr


@pytest.mark.parametrize("legacy", ["TALLYBADGER_PORT", "TALLYBADGER_FRONTEND_PORT", "TALLYBADGER_DB_PORT"])
def test_management_rejects_legacy_ports_in_dotenv(owner, legacy):
    result = owner.install("--yes")
    assert result.returncode == 0, result.stderr
    with (owner.home / "tallybadger-uat" / ".env").open("a") as env:
        env.write(f"export {legacy} = 8080\n")

    status = owner.tbad("status")
    assert status.returncode != 0
    assert legacy in status.stderr
    assert "TALLYBADGER_BASE_PORT" in status.stderr
