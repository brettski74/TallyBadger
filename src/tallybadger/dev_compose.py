"""Run the repository's development Compose stack with its derived ports."""

import os
import sys

from tallybadger.core.config import Settings


def main() -> None:
    try:
        settings = Settings()
    except ValueError as error:
        sys.exit(str(error))
    env = {
        **os.environ,
        "TB_DEV_API_PUBLISHED_PORT": str(settings.port),
        "TB_DEV_DB_PUBLISHED_PORT": str(settings.db_port),
    }
    os.execvpe("docker", ["docker", "compose", *sys.argv[1:]], env)


if __name__ == "__main__":
    main()
