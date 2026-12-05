import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_release_signing.py"
SECRETS = {
    "CAPTURE_APP_KEYSTORE_BASE64": "a2V5c3RvcmU=",
    "CAPTURE_APP_KEYSTORE_PASSWORD": "pw",
    "CAPTURE_APP_KEY_ALIAS": "capture",
    "CAPTURE_APP_KEY_PASSWORD": "pw",
}


def run(env_secrets):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CAPTURE_APP_")}
    env.update(env_secrets)
    return subprocess.run([sys.executable, str(SCRIPT)], env=env, capture_output=True, text=True)


def test_release_passes_with_all_signing_secrets():
    assert run(SECRETS).returncode == 0


@pytest.mark.parametrize("name", sorted(SECRETS))
def test_release_fails_naming_a_missing_secret(name):
    result = run({k: v for k, v in SECRETS.items() if k != name})
    assert result.returncode == 1
    assert name in result.stderr


def test_release_fails_when_a_secret_is_blank():
    assert run({**SECRETS, "CAPTURE_APP_KEYSTORE_BASE64": "  "}).returncode == 1


SIGNED_WORKFLOWS = ["release.yml", "pr-image.yml"]


@pytest.mark.parametrize("workflow", SIGNED_WORKFLOWS)
def test_signed_image_workflows_check_secrets_then_build_requiring_signing(workflow):
    text = (ROOT / ".github" / "workflows" / workflow).read_text()
    check = text.index("scripts/check_release_signing.py")
    build = text.index("docker build")
    assert check < build
    assert "secrets.CAPTURE_APP_KEYSTORE_BASE64" in text[:check]
    command = text[build:]
    assert "CAPTURE_APP_SIGNING=required" in command
    for name in SECRETS:
        assert f"--secret id={name},env={name}" in command


def test_every_image_builds_the_capture_app_from_its_own_source():
    text = (ROOT / "Dockerfile").read_text()
    stage = text.index("AS capture-app")
    assert ":app:assembleRelease" in text[stage:]
    for name in SECRETS:
        assert f"--mount=type=secret,id={name},env={name}" in text[stage:]
    assert "COPY --from=capture-app /out/ ./capture-app/" in text
    assert "ENV TALLYBADGER_CAPTURE_APP_DIR=/app/capture-app" in text


def test_release_assets_are_the_apk_the_image_serves():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    assert "build-context" not in text
    assert "assembleRelease" not in text
    copy = text.index("docker cp")
    assert "/app/capture-app/." in text[copy:copy + 80]
    assert copy < text.index("gh release create")
