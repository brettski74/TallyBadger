import os
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def installer(tmp_path):
    for command, body in {
        "docker": """
case "$1" in
    create) echo fixture-container ;;
    cp) cp "$TEST_REPO/deploy/${2##*/}" "$3" ;;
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
        stub = tmp_path / command
        stub.write_text(f"#!/bin/sh\n{body}\n")
        stub.chmod(0o755)
    env = {
        **os.environ, "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "state"),
        "PATH": f"{tmp_path}:{os.environ['PATH']}", "TEST_REPO": str(ROOT),
    }

    def run(*args, answers="", release_tag="20260101-1200"):
        return subprocess.run(
            ["sh", ROOT / "install.sh", *args], cwd=tmp_path,
            env={**env, "TEST_RELEASE_TAG": release_tag}, input=answers, text=True, capture_output=True,
        )

    return run


def test_install_defaults_skip_used_and_claimed_blocks(installer, tmp_path):
    for expected_port, directory in [(9100, "tallybadger-uat"), (9110, "tallybadger-uat-2")]:
        result = installer(answers="\n" * 9)
        assert result.returncode == 0, result.stderr
        assert f"http://localhost:{expected_port}" in result.stdout
        assert "Image tag or reference [20260101-1200]" in result.stderr
        env = (tmp_path / directory / ".env").read_text()
        assert f"TALLYBADGER_BASE_PORT={expected_port}\n" in env
        assert "TALLYBADGER_INSTANCE_KIND=uat\n" in env
        assert "TALLYBADGER_IMAGE=ghcr.io/brettski74/tallybadger:20260101-1200\n" in env


def test_install_asks_for_image_without_a_release(installer, tmp_path):
    result = installer("--kind", "uat", "--name", "UAT", "--base-port", "9100",
                       "--dir", "uat", answers="pr-320\n" + "\n" * 4, release_tag="")
    assert result.returncode == 0, result.stderr
    assert "Image tag or reference: " in result.stderr
    env = (tmp_path / "uat" / ".env").read_text()
    assert "TALLYBADGER_IMAGE=ghcr.io/brettski74/tallybadger:pr-320\n" in env


def test_install_requires_explicit_image_with_yes_without_a_release(installer, tmp_path):
    result = installer("--yes", release_tag="")
    assert result.returncode != 0
    assert "specify --image" in result.stderr
    assert not (tmp_path / "tallybadger-uat").exists()

    result = installer("--yes", "--image", "pr-320", release_tag="")
    assert result.returncode == 0, result.stderr
    env = (tmp_path / "tallybadger-uat" / ".env").read_text()
    assert "TALLYBADGER_IMAGE=ghcr.io/brettski74/tallybadger:pr-320\n" in env


def test_install_prod_refuses_to_overwrite_existing_instance(installer, tmp_path):
    directory = tmp_path / "custom-prod"
    args = ("--kind", "prod", "--name", "Real books", "--dir", str(directory), "--base-port", "9200", "--yes")
    result = installer(*args)
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    env_path = directory / ".env"
    original = env_path.read_text()
    assert "TALLYBADGER_INSTANCE_KIND=prod\n" in original
    assert "TALLYBADGER_BASE_PORT=9200\n" in original

    refusal = installer(*args)
    assert refusal.returncode != 0
    assert "tallybadger.sh upgrade" in refusal.stderr
    assert env_path.read_text() == original


@pytest.mark.parametrize("tag", ["pr-1", "ghcr.io/brettski74/tallybadger:pr-1"])
def test_prod_upgrade_rejects_non_release_without_changing_instance(installer, tmp_path, tag):
    result = installer("--kind", "prod", "--yes")
    assert result.returncode == 0, result.stderr
    directory = tmp_path / "tallybadger-prod"
    env_path = directory / ".env"
    original = env_path.read_text()

    upgrade = subprocess.run(
        [directory / "tallybadger.sh", "upgrade", tag], capture_output=True, text=True,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
    )

    assert upgrade.returncode != 0
    assert "Prod requires a Release image tag (YYYYMMDD-HHMM)." in upgrade.stderr
    assert env_path.read_text() == original


@pytest.mark.parametrize("flag,message", [
    ("--bogus", "Unknown option"),
    ("--base-port", "needs a value"),
])
def test_install_reports_invalid_flags(installer, flag, message):
    result = installer("--yes", flag)
    assert result.returncode != 0
    assert message in result.stderr


@pytest.mark.parametrize("legacy", ["TALLYBADGER_PORT", "TALLYBADGER_FRONTEND_PORT", "TALLYBADGER_DB_PORT"])
def test_management_rejects_legacy_ports_in_dotenv(installer, tmp_path, legacy):
    result = installer("--yes")
    assert result.returncode == 0, result.stderr
    directory = tmp_path / "tallybadger-uat"
    with (directory / ".env").open("a") as env:
        env.write(f"export {legacy} = 8080\n")

    status = subprocess.run([directory / "tallybadger.sh", "status"], capture_output=True, text=True)
    assert status.returncode != 0
    assert legacy in status.stderr
    assert "TALLYBADGER_BASE_PORT" in status.stderr
