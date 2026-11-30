from argparse import ArgumentParser
from pathlib import Path

from tallybadger.core.config import get_settings
from tallybadger.core.timezone import configure_database_default_timezone
from tallybadger.db import connect_database


def apply_sql_migrations(
    database_url: str, sql_dir: Path | None = None, *, pending_only: bool = False,
) -> list[str]:
    migrations_dir = sql_dir or Path(__file__).resolve().parents[2] / "sql"
    migration_files = sorted(migrations_dir.glob("[0-9][0-9][0-9]_*.sql"))
    if not migration_files:
        if sql_dir is not None or pending_only:
            raise FileNotFoundError(f"No SQL migrations found in {migrations_dir}")
        configure_database_default_timezone(database_url)
        return []

    applied: list[str] = []
    with connect_database(database_url, autocommit=False) as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                recorded: set[str] = set()
                if pending_only:
                    cur.execute("SELECT to_regclass('schema_migrations')")
                    if cur.fetchone()[0] is not None:
                        cur.execute("SELECT version FROM schema_migrations")
                        recorded = {version for version, in cur.fetchall()}
                for migration_file in migration_files:
                    if migration_file.stem in recorded:
                        continue
                    cur.execute(migration_file.read_text(encoding="utf-8"))
                    applied.append(migration_file.name)
    configure_database_default_timezone(database_url)
    return applied


def main() -> None:
    parser = ArgumentParser(description="Apply SQL migrations")
    parser.add_argument("--pending-only", action="store_true", help="Skip migrations already recorded in the database")
    args = parser.parse_args()
    settings = get_settings()
    applied = apply_sql_migrations(settings.database_url, settings.sql_dir, pending_only=args.pending_only)
    for migration in applied:
        print(f"applied {migration}")


if __name__ == "__main__":
    main()
