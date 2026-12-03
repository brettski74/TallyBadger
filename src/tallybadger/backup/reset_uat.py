"""``tbad reset-uat``'s import, run in the UAT ``app`` container (#336).

Reads a Snapshot on stdin and loads it with ``erase-reload`` straight into the
Instance database, so it needs no HTTP credential. User data stays untouched
unless ``--with-users`` is given. Refuses unless the running Instance reports UAT.
"""

from __future__ import annotations

import argparse
import json
import sys
from urllib.error import URLError
from urllib.request import urlopen

from tallybadger.backup.snapshot import (
    detect_snapshot_container,
    import_snapshot,
    import_snapshot_from_gzip_stream,
)
from tallybadger.db import get_connection
from tallybadger.tls import client_context, internal_url


def running_instance_kind() -> str | None:
    """The ``instance_kind`` the running app reports on ``/health``."""
    with urlopen(internal_url() + "/health", timeout=3, context=client_context()) as response:
        return json.load(response).get("instance_kind")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tallybadger.backup.reset_uat")
    parser.add_argument("--with-users", action="store_true",
                        help="Also restore the Snapshot's Users, Roles, API keys and Security settings")
    args = parser.parse_args(argv)

    try:
        kind = running_instance_kind()
    except (URLError, TimeoutError, ValueError) as exc:
        sys.exit(f"Could not verify that the running instance is UAT: {exc}")
    if kind == "prod":
        sys.exit("reset-uat refuses to reset a Prod instance.")
    if kind != "uat":
        sys.exit(f"reset-uat requires a running UAT instance (reported kind: {kind!r}).")

    stdin = sys.stdin.buffer
    skip_user_data = not args.with_users
    try:
        with get_connection() as conn:
            if detect_snapshot_container(stdin.peek(4)[:4]) == "gzip":
                result = import_snapshot_from_gzip_stream(
                    conn, stdin, restore_mode="erase-reload", skip_user_data=skip_user_data
                )
            else:
                result = import_snapshot(
                    conn, stdin.read(), restore_mode="erase-reload", skip_user_data=skip_user_data
                )
    except Exception as exc:
        sys.exit(f"Snapshot import failed: {exc}")
    for warning in (result.format_deprecation_warning, *result.warnings):
        if warning:
            print(warning, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
