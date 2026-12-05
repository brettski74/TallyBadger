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


def test_release_workflow_checks_secrets_before_building_and_removes_the_keystore():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    check = text.index("scripts/check_release_signing.py")
    assert check < text.index("assembleRelease")
    assert "secrets.CAPTURE_APP_KEYSTORE_BASE64" in text[:check]
    assert "debug key" not in text
    cleanup = text.index("if: always()")
    assert "release.keystore" in text[cleanup:]
