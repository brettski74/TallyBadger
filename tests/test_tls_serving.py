from pathlib import Path

from fastapi import Request
from fastapi.testclient import TestClient
import pytest

from tallybadger import main
from tallybadger.core.config import Settings, get_settings


@pytest.fixture
def settings_env(monkeypatch, tmp_path):
    def configure(**values: str) -> None:
        for name in ("TALLYBADGER_TLS", "TALLYBADGER_INSTANCE_KIND", "TALLYBADGER_TLS_SANS", "TALLYBADGER_RELEASE"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("TALLYBADGER_TLS_DIR", str(tmp_path / "tls"))
        for name, value in values.items():
            monkeypatch.setenv(f"TALLYBADGER_{name.upper()}", value)
        get_settings.cache_clear()

    yield configure
    get_settings.cache_clear()


@pytest.fixture
def served(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(main.uvicorn, "run", lambda target, **kwargs: calls.append(kwargs))
    return calls


@pytest.fixture
def echo_client(new_client):
    """``echo_client(app)``: a client for ``app`` with a ``/test-echo`` route that reports the scheme and client host."""

    def make(app) -> TestClient:
        @app.get("/test-echo")
        def echo(request: Request) -> dict[str, str]:
            return {"scheme": request.url.scheme, "client": request.client.host}

        return new_client(app, base_url="http://testserver")

    return make


def test_tls_defaults_to_native():
    assert Settings(_env_file=None).tls == "native"


def test_native_serves_tls_with_a_generated_certificate(settings_env, served, tmp_path):
    settings_env(tls_sans="books,192.168.1.20")

    main.run(["--port", "8080"])

    pair = (tmp_path / "tls" / "current").resolve()
    assert served == [{
        "host": "0.0.0.0", "port": 8080, "factory": False, "proxy_headers": False,
        "ssl_certfile": str(pair / "cert.pem"),
        "ssl_keyfile": str(pair / "key.pem"),
    }]
    assert (pair / "cert.pem").is_file()


def test_native_refuses_to_start_with_half_a_pair(settings_env, served, tmp_path):
    settings_env()
    (tmp_path / "tls").mkdir()
    (tmp_path / "tls" / "cert.pem").write_text("x")

    with pytest.raises(SystemExit, match="not .*key.pem"):
        main.run([])
    assert served == []


def test_proxy_serves_plain_http(settings_env, served, tmp_path):
    settings_env(tls="proxy", instance_kind="prod")

    main.run([])

    assert served == [{"host": "0.0.0.0", "port": get_settings().port, "factory": False, "proxy_headers": False}]
    assert not (tmp_path / "tls").exists()


@pytest.mark.parametrize("kind,release", [("prod", "20261130-0300"), ("uat", "pr-320"), ("prod", "dev")])
def test_off_is_refused_on_every_deployed_instance(settings_env, served, kind, release):
    settings_env(tls="off", instance_kind=kind, release=release)

    with pytest.raises(SystemExit, match="TALLYBADGER_TLS=off is for development only"):
        main.run([])
    assert served == []


def test_off_serves_plain_http_in_dev(settings_env, served):
    settings_env(tls="off", instance_kind="uat")

    main.run([])

    assert served[0]["proxy_headers"] is False and "ssl_certfile" not in served[0]


def test_proxy_trusts_forwarded_headers_from_one_hop(settings_env, echo_client):
    settings_env(tls="proxy")
    client = echo_client(main.create_app())

    response = client.get("/test-echo", headers={
        "X-Forwarded-Proto": "https",
        "X-Forwarded-For": "10.9.9.9, 203.0.113.7",
    })

    assert response.json() == {"scheme": "https", "client": "203.0.113.7"}


@pytest.mark.parametrize("mode", ["native", "off"])
def test_other_modes_ignore_forwarded_headers(settings_env, mode, echo_client):
    settings_env(tls=mode)
    client = echo_client(main.create_app())

    response = client.get("/test-echo", headers={
        "X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.7",
    })

    assert response.json() == {"scheme": "http", "client": "testclient"}
