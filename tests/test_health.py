from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tallybadger.core.config import get_settings
from tallybadger.main import create_app


@pytest.mark.parametrize(
    ("env", "release", "name", "kind"),
    [
        ({}, "dev", "TallyBadger", "uat"),
        ({"TALLYBADGER_INSTANCE_NAME": "Sandbox Ledger"}, "dev", "Sandbox Ledger", "uat"),
        ({"TALLYBADGER_INSTANCE_KIND": "Prod"}, "dev", "TallyBadger", "uat"),
        ({"TALLYBADGER_INSTANCE_KIND": "prod"}, "dev", "TallyBadger", "prod"),
        (
            {
                "TALLYBADGER_RELEASE": "pr-295",
                "TALLYBADGER_INSTANCE_NAME": "Kitchen UAT",
                "TALLYBADGER_INSTANCE_KIND": "uat",
            },
            "pr-295",
            "Kitchen UAT",
            "uat",
        ),
    ],
)
def test_health(
    http_client: TestClient,
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env: dict[str, str], release: str,
    name: str, kind: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    for key in ("TALLYBADGER_RELEASE", "TALLYBADGER_INSTANCE_NAME", "TALLYBADGER_INSTANCE_KIND"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    try:
        r = http_client.get("/health")
    finally:
        get_settings.cache_clear()
    assert r.status_code == 200
    assert r.json() == {
        "status": "ok",
        "app": "TallyBadger",
        "release": release,
        "instance_name": name,
        "instance_kind": kind,
    }


def test_root(http_client: TestClient) -> None:
    r = http_client.get("/")
    assert r.status_code == 200
    body = r.json()
    assert body["app"] == "TallyBadger"


def test_built_ui_and_api_share_an_origin(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text('<script src="/assets/app.js"></script>')
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "app.js").write_text('console.log("TallyBadger");')
    deployed = TestClient(create_app(ui_dir=tmp_path))

    root = deployed.get("/")
    assert root.status_code == 200
    assert root.headers["content-type"].startswith("text/html")
    assert '<script src="/assets/app.js"></script>' in root.text
    js = deployed.get("/assets/app.js")
    assert js.status_code == 200
    assert js.text == 'console.log("TallyBadger");'
    assert deployed.get("/health").json()["status"] == "ok"
    assert deployed.get("/health/", follow_redirects=False).status_code == 307
    assert deployed.get("/unknown").status_code == 404


@pytest.fixture
def settings_env(monkeypatch: pytest.MonkeyPatch):
    def build(**env: str) -> TestClient:
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        return TestClient(create_app())

    yield build
    get_settings.cache_clear()


@pytest.mark.parametrize("origin", ["http://127.0.0.1:9080", "http://[::1]:9080"])
def test_dev_cors_preflight_allows_the_vite_origins(settings_env, origin: str) -> None:
    client = settings_env(TALLYBADGER_TLS="off")
    r = client.options(
        "/accounts", headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
    )
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == origin


@pytest.mark.parametrize("tls", ["native", "proxy"])
def test_deployed_cors_allows_no_other_origins(settings_env, tls: str) -> None:
    client = settings_env(TALLYBADGER_TLS=tls)
    r = client.options(
        "/accounts",
        headers={"Origin": "http://127.0.0.1:9080", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in r.headers
