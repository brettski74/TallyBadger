from tallybadger.core.config import Settings


def test_database_url_defaults_to_configured_db_port(monkeypatch) -> None:
    monkeypatch.delenv("TALLYBADGER_DATABASE_URL", raising=False)
    monkeypatch.setenv("TALLYBADGER_DB_PORT", "55432")

    assert Settings(_env_file=None).database_url == (
        "postgresql://tallybadger:tallybadger@127.0.0.1:55432/tallybadger"
    )


def test_explicit_database_url_wins_over_db_port(monkeypatch) -> None:
    monkeypatch.setenv("TALLYBADGER_DB_PORT", "55432")
    monkeypatch.setenv("TALLYBADGER_DATABASE_URL", "postgresql://u:p@db.example:6000/x")

    assert Settings(_env_file=None).database_url == "postgresql://u:p@db.example:6000/x"
