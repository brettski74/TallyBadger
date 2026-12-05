import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tallybadger.core.config import get_settings

pytestmark = pytest.mark.integration

APK_BYTES = b"PK\x03\x04 pretend apk"


@pytest.fixture
def apk_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    directory = tmp_path / "companion-app"
    directory.mkdir()
    monkeypatch.setenv("TALLYBADGER_COMPANION_APP_DIR", str(directory))
    get_settings.cache_clear()
    yield directory
    get_settings.cache_clear()


def _bundle(directory: Path) -> None:
    (directory / "tallybadger-companion.apk").write_bytes(APK_BYTES)
    (directory / "tallybadger-companion-version.json").write_text(
        json.dumps({"version_name": "20261205-0130", "version_code": 3_000_000}),
    )


def test_serves_bundled_apk_and_version_without_sign_in(new_client, apk_dir: Path) -> None:
    _bundle(apk_dir)
    anonymous = new_client()

    apk = anonymous.get("/companion-app/apk")
    assert apk.status_code == 200
    assert apk.headers["content-type"] == "application/vnd.android.package-archive"
    assert 'filename="tallybadger-companion-20261205-0130.apk"' in apk.headers["content-disposition"]
    assert apk.content == APK_BYTES

    version = anonymous.get("/companion-app/version")
    assert version.status_code == 200
    assert version.json() == {"version_name": "20261205-0130", "version_code": 3_000_000}


def test_both_routes_are_404_without_a_bundle(new_client, apk_dir: Path) -> None:
    anonymous = new_client()
    assert anonymous.get("/companion-app/apk").status_code == 404
    assert anonymous.get("/companion-app/version").status_code == 404


def test_apk_without_metadata_is_not_served(new_client, apk_dir: Path) -> None:
    (apk_dir / "tallybadger-companion.apk").write_bytes(APK_BYTES)
    anonymous = new_client()
    assert anonymous.get("/companion-app/apk").status_code == 404
    assert anonymous.get("/companion-app/version").status_code == 404


def test_missing_metadata_names_the_file(new_client, apk_dir: Path) -> None:
    (apk_dir / "tallybadger-companion.apk").write_bytes(APK_BYTES)
    response = new_client().get("/companion-app/version")
    assert response.status_code == 404
    assert str(apk_dir / "tallybadger-companion-version.json") in response.json()["detail"]


def test_missing_apk_names_the_file(new_client, apk_dir: Path) -> None:
    (apk_dir / "tallybadger-companion-version.json").write_text(json.dumps({"version_name": "x", "version_code": 1}))
    response = new_client().get("/companion-app/apk")
    assert response.status_code == 404
    assert str(apk_dir / "tallybadger-companion.apk") in response.json()["detail"]


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("{not json", "not valid JSON"),
        (json.dumps({"version_code": 1}), "version_name"),
        (json.dumps({"version_name": "x"}), "version_code"),
        (json.dumps({"version_name": "x", "version_code": "abc"}), "version_code"),
        (json.dumps([1, 2]), "JSON object"),
    ],
)
def test_malformed_metadata_is_a_server_error_naming_the_file_and_field(
    new_client, apk_dir: Path, caplog: pytest.LogCaptureFixture, content: str, expected: str,
) -> None:
    (apk_dir / "tallybadger-companion.apk").write_bytes(APK_BYTES)
    metadata = apk_dir / "tallybadger-companion-version.json"
    metadata.write_text(content)
    response = new_client().get("/companion-app/version")
    assert response.status_code == 500
    assert str(metadata) in response.json()["detail"]
    assert expected in response.json()["detail"]
    assert str(metadata) in caplog.text


def test_404_when_no_directory_is_configured(
    http_client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TALLYBADGER_COMPANION_APP_DIR", raising=False)
    get_settings.cache_clear()
    try:
        assert http_client.get("/companion-app/apk").status_code == 404
        assert http_client.get("/companion-app/version").status_code == 404
    finally:
        get_settings.cache_clear()
