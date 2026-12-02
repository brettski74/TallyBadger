import pytest

from tallybadger.core.config import Settings


def test_database_url_defaults_to_configured_db_port(monkeypatch) -> None:
    monkeypatch.delenv("TALLYBADGER_DATABASE_URL", raising=False)
    monkeypatch.setenv("TALLYBADGER_BASE_PORT", "55430")

    assert Settings(_env_file=None).database_url == (
        "postgresql://tallybadger:tallybadger@127.0.0.1:55432/tallybadger"
    )


def test_explicit_database_url_wins_over_db_port(monkeypatch) -> None:
    monkeypatch.setenv("TALLYBADGER_BASE_PORT", "55430")
    monkeypatch.setenv("TALLYBADGER_DATABASE_URL", "postgresql://u:p@db.example:6000/x")

    assert Settings(_env_file=None).database_url == "postgresql://u:p@db.example:6000/x"


@pytest.mark.parametrize("legacy", ["TALLYBADGER_PORT", "TALLYBADGER_FRONTEND_PORT", "TALLYBADGER_DB_PORT"])
def test_legacy_ports_in_dotenv_are_rejected(tmp_path, legacy) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(f"export {legacy} = 8080\nTALLYBADGER_BASE_PORT=9200\n")

    with pytest.raises(ValueError, match=f"{legacy}.*TALLYBADGER_BASE_PORT"):
        Settings(_env_file=dotenv)


def test_default_dev_block():
    settings = Settings(_env_file=None)

    assert (settings.frontend_port, settings.port, settings.db_port) == (9080, 9081, 9082)
