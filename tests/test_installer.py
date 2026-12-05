import os
from pathlib import Path
import re
import stat
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


ADMIN_ANSWERS = "\n" + "owner passphrase\n" * 2


@pytest.fixture
def stubs(tmp_path):
    bin_dir = tmp_path / "stubs"
    bin_dir.mkdir()
    for command, body in {
        "docker": """
printf '%s\\n' "$*" >> "$TEST_DOCKER_LOG"
test "$1" != compose || printf '%s\\n' "${TALLYBADGER_PUBLISH_APP-unset}" >> "$TEST_DOCKER_LOG.publish"
case "$1" in
    create) echo fixture-container ;;
    cp) cp "$TEST_REPO/deploy/${2##*/}" "$3" ;;
    volume) test "$2" != ls || test -z "${TEST_DOCKER_VOLUMES-}" || printf '%s\\n' $TEST_DOCKER_VOLUMES ;;
    ps)
        case "$*" in
            *working_dir*) test -z "${TEST_DOCKER_DIRS-}" || printf '%s\\n' "$TEST_DOCKER_DIRS" ;;
        esac ;;
    compose)
        case "$*" in
            *"tallybadger-admin users-exist"*) echo "${TEST_USERS_EXIST:-no}" ;;
            *"tallybadger-admin create-admin"*|*"tallybadger-admin reset-password"*)
                IFS= read -r first; IFS= read -r second
                printf '%s\n' "$first" >> "$TEST_DOCKER_LOG.passwords"
                test "${#first}" -ge 12 && test "$first" = "$second" ||
                    { echo 'Password must be at least 12 characters.' >&2; exit 2; } ;;
            *"tallybadger-backup once"*) echo 'Saved snapshot: tallybadger-complete-20260101-000000.tar.gz' ;;
            *"tallybadger.tls install"*)
                test "${TEST_INSTALL_CERT_STATUS:-0}" = 0 ||
                    { echo 'tbad install-cert: The certificate expired on 2026-01-01.' >&2; exit 1; } ;;
            *"tallybadger.tls describe"*) printf '%s\\n' 'Certificate expires: 2028-01-01 (in 400 days)' \
                'Certificate SHA-256: AB:CD' ;;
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
        "hostname": """
case "$*" in
    -f) echo books.home.lan ;;
    *) echo books ;;
esac
""",
        "ip": """
case "$*" in
    "-o -4 addr show scope global") echo '2: eth0    inet 192.168.1.20/24 brd 192.168.1.255 scope global eth0' ;;
    "-o -6 addr show scope global") echo '2: eth0    inet6 2001:db8::20/64 scope global dynamic' ;;
    *) exit 1 ;;
esac
""",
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
    directory = owner.home / "tallybadger"
    assert sorted(path.name for path in directory.iterdir()) == [".env", "backups", "compose.yml", "tls"]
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


def readme_tbad_commands():
    """The `tbad ...` usages listed in the README's Manage an Instance table."""
    rows = re.findall(r"^\| `tbad ([^`]+)` \|", (ROOT / "README.md").read_text(), re.M)
    return [row.replace("\\|", "|") for row in rows]


@pytest.mark.parametrize("args", [["help"], ["--help"], ["-h"]])
def test_tbad_help_lists_each_command_on_its_own_line_with_a_description(owner, args):
    assert owner.install("--yes").returncode == 0
    run = owner.tbad(*args)
    assert run.returncode == 0, run.stderr
    lines = run.stdout.splitlines()
    commands = readme_tbad_commands()
    assert len(commands) > 10
    for command in commands:
        matching = [line for line in lines if re.fullmatch(rf"  {re.escape(command)}  +\S.*", line)]
        assert len(matching) == 1, (command, run.stdout)
    assert max(len(line) for line in lines) <= 100
    assert owner.compose_calls() == []


def test_tbad_usage_errors_print_the_command_list(owner):
    assert owner.install("--yes").returncode == 0
    run = owner.tbad("bogus")
    assert run.returncode == 2
    assert "\n  up  " in run.stderr and "\n  rotate-service-key  " in run.stderr


def test_shipped_tbad_without_an_instance_directory_refuses_to_run(owner):
    run = subprocess.run(["sh", ROOT / "deploy" / "tbad", "status"], env=owner.env,
                         text=True, capture_output=True)
    assert run.returncode != 0
    assert "install.sh" in run.stderr


def test_install_defaults_skip_ports_used_or_claimed_by_other_accounts(accounts):
    first = accounts("first")
    result = first.install(answers="\n" * 9 + ADMIN_ANSWERS)
    assert result.returncode == 0, result.stderr
    assert "https://localhost:9100" in result.stdout
    assert "Image tag or reference [20260101-1200]" in result.stderr
    env = (first.home / "tallybadger" / ".env").read_text()
    assert "TALLYBADGER_BASE_PORT=9100\n" in env
    assert "TALLYBADGER_INSTANCE_KIND=uat\n" in env
    assert "TALLYBADGER_IMAGE=ghcr.io/brettski74/tallybadger:20260101-1200\n" in env

    second = accounts("second")
    result = second.install(answers="\n" * 9 + ADMIN_ANSWERS, TEST_DOCKER_DIRS=str(first.home / "tallybadger"))
    assert result.returncode == 0, result.stderr
    assert "https://localhost:9110" in result.stdout
    assert "TALLYBADGER_BASE_PORT=9110\n" in (second.home / "tallybadger" / ".env").read_text()


def test_install_skips_port_blocks_whose_database_volume_survives(accounts):
    """A stopped Instance (`tbad down`, or a deleted directory) leaves its volume; reusing its project would reuse its database."""
    volumes = "tb-tallybadger-9100_pgdata tb-books-9110_pgdata unrelated_9120"
    owner = accounts("owner")
    result = owner.install("--yes", TEST_DOCKER_VOLUMES=volumes)
    assert result.returncode == 0, result.stderr
    env = (owner.home / "tallybadger" / ".env").read_text()
    assert "TALLYBADGER_BASE_PORT=9120\n" in env
    assert "COMPOSE_PROJECT_NAME=tb-tallybadger-9120\n" in env

    taken = accounts("second").install("--yes", "--base-port", "9100", TEST_DOCKER_VOLUMES=volumes)
    assert taken.returncode != 0
    assert "Port block 9100-9109 is already in use or claimed." in taken.stderr


def test_install_asks_for_image_without_a_release(owner):
    result = owner.install("--kind", "uat", "--name", "UAT", "--base-port", "9100",
                           "--dir", "uat", answers="pr-320\n" + "\n" * 4 + ADMIN_ANSWERS, release_tag="")
    assert result.returncode == 0, result.stderr
    assert "Image tag or reference: " in result.stderr
    env = (owner.home / "uat" / ".env").read_text()
    assert "TALLYBADGER_IMAGE=ghcr.io/brettski74/tallybadger:pr-320\n" in env


def test_install_requires_explicit_image_with_yes_without_a_release(owner):
    result = owner.install("--yes", release_tag="")
    assert result.returncode != 0
    assert "specify --image" in result.stderr
    assert not (owner.home / "tallybadger").exists()
    assert not owner.tbad_path.exists()

    result = owner.install("--yes", "--image", "pr-320", release_tag="")
    assert result.returncode == 0, result.stderr
    env = (owner.home / "tallybadger" / ".env").read_text()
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
    assert not (owner.home / "tallybadger").exists()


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
    directory = owner.home / "tallybadger"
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


def test_install_defaults_to_tallybadger_directory_whatever_the_name(owner):
    result = owner.install("--kind", "prod", "--name", "Real books", "--yes")
    assert result.returncode == 0, result.stderr
    assert "TALLYBADGER_INSTANCE_NAME=" in (owner.home / "tallybadger" / ".env").read_text()
    assert sorted(path.name for path in owner.home.iterdir() if path.name.startswith("tallybadger")) == ["tallybadger"]


@pytest.mark.parametrize("tag", ["pr-1", "ghcr.io/brettski74/tallybadger:pr-1"])
def test_prod_upgrade_rejects_non_release_without_changing_instance(owner, tag):
    result = owner.install("--kind", "prod", "--yes")
    assert result.returncode == 0, result.stderr
    env_path = owner.home / "tallybadger" / ".env"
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
    with (owner.home / "tallybadger" / ".env").open("a") as env:
        env.write(f"export {legacy} = 8080\n")

    status = owner.tbad("status")
    assert status.returncode != 0
    assert legacy in status.stderr
    assert "TALLYBADGER_BASE_PORT" in status.stderr


def instance_env(account, name="tallybadger"):
    return account.home / name / ".env"


def test_install_configures_https_for_this_hosts_names(owner):
    result = owner.install("--yes")
    assert result.returncode == 0, result.stderr

    env = instance_env(owner).read_text()
    assert "TALLYBADGER_TLS=native\n" in env
    assert ("TALLYBADGER_TLS_SANS='books,books.home.lan,192.168.1.20,2001:db8::20,"
            "localhost,127.0.0.1,app'\n") in env
    assert "TallyBadger is healthy: https://localhost:" in result.stdout
    assert "  tbad install-cert <cert.pem> <key.pem> | --self-signed" in result.stdout


def publish_bindings(account):
    return Path(f"{account.docker_log}.publish").read_text().split()


@pytest.mark.parametrize("mode,binding", [("native", "9100"), ("proxy", "127.0.0.1:9100")])
def test_tbad_publishes_the_app_for_the_tls_mode(owner, mode, binding):
    assert owner.install("--yes", "--base-port", "9100").returncode == 0
    with instance_env(owner).open("a") as env:
        env.write(f"TALLYBADGER_TLS={mode}\n")
    Path(f"{owner.docker_log}.publish").write_text("")

    assert owner.tbad("up").returncode == 0
    assert publish_bindings(owner) == [binding]


@pytest.mark.parametrize("mode", ["off", "plain"])
def test_tbad_refuses_tls_modes_a_deployed_instance_does_not_offer(owner, mode):
    assert owner.install("--yes").returncode == 0
    with instance_env(owner).open("a") as env:
        env.write(f"TALLYBADGER_TLS={mode}\n")

    run = owner.tbad("up")
    assert run.returncode != 0
    assert "TALLYBADGER_TLS must be native or proxy" in run.stderr
    assert owner.compose_calls() == []


def test_install_cert_checks_in_the_app_image_then_restarts_app(owner, tmp_path):
    assert owner.install("--yes").returncode == 0
    directory = owner.home / "tallybadger"
    compose = (f"compose --project-directory {directory} --env-file {directory}/.env "
               f"-f {directory}/compose.yml")
    (tmp_path / "cert.pem").write_text("cert")
    (tmp_path / "key.pem").write_text("key")
    mounts = (f"-v {tmp_path}/cert.pem:/run/tallybadger-incoming/cert.pem:ro "
              f"-v {tmp_path}/key.pem:/run/tallybadger-incoming/key.pem:ro")
    check = (f"{compose} run --rm --no-deps -T {mounts} app python -m tallybadger.tls install"
             " /run/tallybadger-incoming/cert.pem /run/tallybadger-incoming/key.pem")
    restart = f"{compose} restart app"

    run = owner.tbad("install-cert", str(tmp_path / "cert.pem"), str(tmp_path / "key.pem"))
    assert run.returncode == 0, run.stderr
    assert owner.compose_calls() == [check, restart]

    run = owner.tbad("install-cert", "--force", str(tmp_path / "cert.pem"), str(tmp_path / "key.pem"))
    assert run.returncode == 0, run.stderr
    assert owner.compose_calls() == [check.replace("tls install", "tls install --force"), restart]

    run = owner.tbad("install-cert", "--self-signed")
    assert run.returncode == 0, run.stderr
    assert owner.compose_calls() == [
        f"{compose} run --rm --no-deps -T app python -m tallybadger.tls self-signed", restart,
    ]


def test_install_cert_rejection_leaves_app_running(owner, tmp_path):
    assert owner.install("--yes").returncode == 0
    (tmp_path / "cert.pem").write_text("cert")
    (tmp_path / "key.pem").write_text("key")
    owner.env["TEST_INSTALL_CERT_STATUS"] = "1"

    run = owner.tbad("install-cert", str(tmp_path / "cert.pem"), str(tmp_path / "key.pem"))
    assert run.returncode == 1
    assert "expired" in run.stderr
    assert not any(call.endswith("restart app") for call in owner.compose_calls())


@pytest.mark.parametrize("args,message", [
    (["install-cert"], "Usage: tbad"),
    (["install-cert", "--force"], "Usage: tbad"),
    (["install-cert", "cert.pem"], "Usage: tbad"),
    (["install-cert", "/missing/cert.pem", "/missing/key.pem"], "Cannot read /missing/cert.pem"),
])
def test_install_cert_rejects_bad_arguments_without_touching_the_instance(owner, args, message):
    assert owner.install("--yes").returncode == 0
    run = owner.tbad(*args)
    assert run.returncode != 0
    assert message in run.stderr
    assert owner.compose_calls() == []


def test_status_shows_certificate_expiry_and_fingerprint(owner):
    assert owner.install("--yes").returncode == 0
    status = owner.tbad("status")
    assert "Certificate expires: 2028-01-01 (in 400 days)\nCertificate SHA-256: AB:CD\n" in status.stdout


FLAGS = ("--kind", "uat", "--name", "UAT", "--base-port", "9100", "--dir", "uat",
         "--backup-dir", "backups", "--backup-time", "03:00", "--backup-retention-days", "30",
         "--timezone", "UTC", "--image", "pr-2")


def _admin_calls(account):
    return [c for c in account.compose_calls() if "tallybadger-admin" in c and "users-exist" not in c]


def test_install_creates_the_first_admin_and_asks_again_after_a_rejected_password(owner):
    result = owner.install(*FLAGS, answers="\n" + "too short\n" * 2 + "owner passphrase\n" * 2)
    assert result.returncode == 0, result.stderr
    assert "Admin username [admin]: " in result.stderr
    assert result.stderr.count("Password for admin: ") == 2
    assert "Password must be at least 12 characters." in result.stderr
    assert [c.split(" exec ")[1] for c in _admin_calls(owner)] == [
        "-T app tallybadger-admin create-admin --username admin",
    ] * 2
    assert owner.docker_log.with_suffix(".log.passwords").read_text() == "too short\nowner passphrase\n"
    assert "owner passphrase" not in result.stdout + result.stderr
    assert "run tbad create-admin" not in result.stdout


def test_install_admin_user_flag_presets_the_username(owner):
    result = owner.install(*FLAGS, "--admin-user", "brett", answers="owner passphrase\n" * 2)
    assert result.returncode == 0, result.stderr
    assert "Admin username" not in result.stderr
    assert _admin_calls(owner)[0].endswith("create-admin --username brett")


def test_install_with_yes_skips_the_admin_and_says_how_to_create_one(owner):
    result = owner.install("--yes")
    assert result.returncode == 0, result.stderr
    assert _admin_calls(owner) == []
    assert "run tbad create-admin" in result.stdout


@pytest.mark.parametrize("args,expected", [
    (["create-admin"], "create-admin"),
    (["create-admin", "--username", "brett"], "create-admin --username brett"),
    (["reset-password", "brett"], "reset-password brett"),
])
def test_tbad_admin_commands_run_in_the_app_container(owner, args, expected):
    assert owner.install("--yes").returncode == 0
    owner.docker_log.write_text("")
    run = subprocess.run([owner.tbad_path, *args], env=owner.env, text=True,
                         capture_output=True, input="owner passphrase\n" * 2)
    assert run.returncode == 0, run.stderr
    assert owner.compose_calls()[0].endswith(f"exec -T app tallybadger-admin {expected}")


@pytest.mark.parametrize("args", [["create-admin", "brett"], ["reset-password"], ["create-admin", "--force", "x"]])
def test_tbad_admin_commands_reject_bad_arguments(owner, args):
    assert owner.install("--yes").returncode == 0
    run = owner.tbad(*args)
    assert run.returncode == 2 and "Usage: tbad" in run.stderr
    assert owner.compose_calls() == []


@pytest.mark.parametrize("users,line", [("yes", "Users: yes"), ("no", "Users: none (run tbad create-admin)")])
def test_status_reports_whether_any_user_exists(owner, users, line):
    assert owner.install("--yes").returncode == 0
    owner.env["TEST_USERS_EXIST"] = users
    status = owner.tbad("status")
    assert line in status.stdout.splitlines()


@pytest.mark.parametrize("users,offered", [("no", True), ("yes", False)])
def test_upgrade_says_to_create_an_admin_when_no_user_exists(owner, users, offered):
    assert owner.install("--yes").returncode == 0
    owner.env["TEST_USERS_EXIST"] = users
    upgrade = owner.tbad("upgrade", "pr-2")
    assert upgrade.returncode == 0, upgrade.stderr
    assert ("No User exists yet: run tbad create-admin." in upgrade.stdout) is offered


SERVICE_KEY = re.compile(r"^TALLYBADGER_SERVICE_API_KEY=(tb_[0-9a-f]{16}_[A-Za-z0-9_-]{43})$", re.M)


def service_keys(account):
    return SERVICE_KEY.findall(instance_env(account).read_text())


def test_install_generates_a_service_api_key_that_restarts_keep(owner):
    assert owner.install("--yes").returncode == 0
    [key] = service_keys(owner)
    assert stat.S_IMODE(instance_env(owner).stat().st_mode) == 0o600

    for args in (["restart"], ["up"]):
        assert owner.tbad(*args).returncode == 0
    assert service_keys(owner) == [key]


def test_up_adds_a_service_api_key_an_older_instance_lacks(owner):
    assert owner.install("--yes").returncode == 0
    env = instance_env(owner)
    env.write_text(SERVICE_KEY.sub("", env.read_text()))
    assert service_keys(owner) == []

    run = owner.tbad("up")
    assert run.returncode == 0, run.stderr
    assert len(service_keys(owner)) == 1


def test_rotate_service_key_writes_a_new_secret_and_recreates_app_and_backup(owner):
    assert owner.install("--yes").returncode == 0
    [old] = service_keys(owner)
    directory = owner.home / "tallybadger"

    run = owner.tbad("rotate-service-key")
    assert run.returncode == 0, run.stderr
    [new] = service_keys(owner)
    assert new != old and new.split("_")[1] != old.split("_")[1]
    assert old not in run.stdout + run.stderr and new not in run.stdout + run.stderr
    assert stat.S_IMODE(instance_env(owner).stat().st_mode) == 0o600
    compose = (f"compose --project-directory {directory} --env-file {directory}/.env "
               f"-f {directory}/compose.yml")
    assert owner.compose_calls() == [
        f"{compose} up -d --wait --wait-timeout 120 --force-recreate app backup",
    ]


def test_rotate_service_key_takes_no_arguments(owner):
    assert owner.install("--yes").returncode == 0
    run = owner.tbad("rotate-service-key", "now")
    assert run.returncode == 2 and "rotate-service-key" in run.stderr


LEGACY_ENV = """COMPOSE_PROJECT_NAME=tb-tallybadger-prod-9100
TALLYBADGER_IMAGE=ghcr.io/brettski74/tallybadger:20261130-0300
TALLYBADGER_BASE_PORT=9100
TALLYBADGER_DB_VOLUME=pgdata
TALLYBADGER_INSTANCE_KIND=prod
TALLYBADGER_INSTANCE_NAME=Prod
TALLYBADGER_DB_PASSWORD=0123456789abcdef
TZ=America/Toronto
"""


def legacy_instance(account, extra_env=""):
    """A pre-#322 Instance just upgraded by its old tallybadger.sh: new compose.yml and transitional script."""
    directory = account.home / "tallybadger-prod"
    directory.mkdir(parents=True)
    env = directory / ".env"
    env.write_text(LEGACY_ENV + extra_env)
    env.chmod(0o600)
    for name in ("compose.yml", "tallybadger.sh"):
        (directory / name).write_text((ROOT / "deploy" / name).read_text())
    (directory / "tallybadger.sh").chmod(0o755)
    return directory


def run_legacy_script(account, directory, *args):
    account.docker_log.write_text("")
    return subprocess.run(
        [directory / "tallybadger.sh", *args], cwd="/", env=account.env, text=True, capture_output=True,
    )


@pytest.mark.parametrize("args", [["status"], ["upgrade", "20261201-0300"], []])
def test_any_transitional_tallybadger_sh_command_finishes_the_upgrade_to_tbad(owner, args):
    directory = legacy_instance(owner)

    run = run_legacy_script(owner, directory, *args)

    assert run.returncode == 0, run.stderr
    env = (directory / ".env").read_text()
    assert env.startswith(LEGACY_ENV)
    assert "\nTALLYBADGER_TLS=native\n" in env
    assert ("\nTALLYBADGER_TLS_SANS='books,books.home.lan,192.168.1.20,2001:db8::20,localhost,127.0.0.1,app'\n"
            in env)
    assert len(SERVICE_KEY.findall(env)) == 1
    assert stat.S_IMODE((directory / ".env").stat().st_mode) == 0o600
    assert not (directory / "tallybadger.sh").exists()
    assert f"instance_dir='{directory}'" in owner.tbad_path.read_text()
    assert os.access(owner.tbad_path, os.X_OK)
    assert "From now on, manage this Instance with tbad" in run.stdout

    compose = (f"compose --project-directory {directory} --env-file {directory}/.env "
               f"-f {directory}/compose.yml")
    calls = owner.compose_calls()
    assert calls[0].startswith(f"{compose} run --rm --no-deps -T -e TALLYBADGER_TLS_SANS=books,")
    assert "python -m tallybadger.tls self-signed" in calls[0]
    assert calls[1:3] == [f"{compose} down", f"{compose} up -d --wait --wait-timeout 120"]

    status = owner.tbad("status")
    assert status.returncode == 0, status.stderr


def test_finish_upgrade_keeps_settings_the_instance_already_has(owner):
    key = "tb_0123456789abcdef_" + "A" * 43
    directory = legacy_instance(
        owner, f"TALLYBADGER_TLS_SANS=books.example\nTALLYBADGER_SERVICE_API_KEY={key}\n")
    (directory / "tls").mkdir()

    run = run_legacy_script(owner, directory, "status")

    assert run.returncode == 0, run.stderr
    env = (directory / ".env").read_text()
    assert "TALLYBADGER_TLS_SANS=books.example\n" in env and env.count("TALLYBADGER_TLS_SANS=") == 1
    assert SERVICE_KEY.findall(env) == [key]
    assert not any(" run " in call for call in owner.compose_calls())


@pytest.mark.parametrize("users,offered", [("no", True), ("yes", False)])
def test_finish_upgrade_offers_create_admin_when_no_user_exists(owner, users, offered):
    directory = legacy_instance(owner)
    owner.env["TEST_USERS_EXIST"] = users

    run = run_legacy_script(owner, directory, "status")

    assert run.returncode == 0, run.stderr
    assert ("No User exists yet: run tbad create-admin." in run.stdout) is offered


def test_finish_upgrade_refuses_when_tbad_already_manages_another_instance(owner):
    assert owner.install("--yes").returncode == 0
    tbad_before = owner.tbad_path.read_text()
    directory = legacy_instance(owner)

    run = run_legacy_script(owner, directory, "status")

    assert run.returncode != 0
    assert f"This account already has an Instance at {owner.home / 'tallybadger'}" in run.stderr
    assert (directory / ".env").read_text() == LEGACY_ENV
    assert (directory / "tallybadger.sh").exists()
    assert owner.tbad_path.read_text() == tbad_before
    assert owner.compose_calls() == []
