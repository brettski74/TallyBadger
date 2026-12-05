"""`tallybadger-admin`: create the first admin and reset passwords from the command line (#327).

Both `tbad` front ends call it: the deployed one inside the app container, the dev one
in the dev virtualenv. create-admin reads the password twice with hidden input on a terminal,
or as two lines on stdin otherwise; it is never accepted as an argument. reset-password prints
a generated one-time temporary password instead.
Exit status 2 means the password was rejected, so callers can ask again.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from collections.abc import Callable, Sequence

from tallybadger.auth.passwords import PasswordPolicyError, UsernameError
from tallybadger.auth.service import AuthService, UserExistsError, UserNotFoundError

PASSWORD_REJECTED = 2
INTERACTIVE_ATTEMPTS = 3


class PasswordRejected(Exception):
    pass


def _read_new_password(prompt: str, check: Callable[[str], str | None]) -> str:
    """Read a new password twice; ``check`` returns why the policy refuses it, or None."""
    if sys.stdin.isatty():
        for attempt in range(INTERACTIVE_ATTEMPTS):
            try:
                return _checked(getpass.getpass(f"{prompt}: "), getpass.getpass("Repeat it: "), check)
            except PasswordRejected as exc:
                print(exc, file=sys.stderr)
                if attempt + 1 == INTERACTIVE_ATTEMPTS:
                    raise
    first = sys.stdin.readline().rstrip("\n")
    second = sys.stdin.readline().rstrip("\n")
    return _checked(first, second, check)


def _checked(first: str, second: str, check: Callable[[str], str | None]) -> str:
    if first != second:
        raise PasswordRejected("The passwords do not match.")
    failure = check(first)
    if failure:
        raise PasswordRejected(failure)
    return first


def _policy(auth: AuthService, username: str) -> Callable[[str], str | None]:
    return lambda password: auth.check_password(username, password).failure


def _create_admin(auth: AuthService, username: str | None) -> None:
    if username is None:
        username = "admin"
        if sys.stdin.isatty():
            username = input("Admin username [admin]: ").strip() or "admin"
    password = _read_new_password(f"Password for {username}", _policy(auth, username))
    name = auth.create_user(username, password)
    print(f"Created User {name}. Sign in at the Instance's address.")


def _reset_password(auth: AuthService, username: str) -> None:
    password = auth.reset_password(username)
    print(f"Temporary password for {username}: {password}")
    print("It works for one sign-in, where they must choose a new password.")


def _ensure_dev_user(auth: AuthService, username: str) -> None:
    password = sys.stdin.readline().rstrip("\n")
    try:
        auth.create_user(username, password)
    except UserExistsError:
        auth.set_password(username, password)


def _users_exist(auth: AuthService, username: str | None) -> bool:
    if username is None:
        return auth.users_exist()
    try:
        auth.get_user_id(username)
    except UserNotFoundError:
        return False
    return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tallybadger-admin", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-admin", help="Create an administrator User")
    create.add_argument("--username")
    reset = sub.add_parser("reset-password", help="Print a temporary password, end the User's Sessions")
    reset.add_argument("username")
    exist = sub.add_parser("users-exist", help="Print yes or no: does any User (or the User named) exist")
    exist.add_argument("username", nargs="?")
    dev = sub.add_parser("ensure-dev-user", help=argparse.SUPPRESS)
    dev.add_argument("username")
    return parser


def main(argv: Sequence[str] | None = None, auth: AuthService | None = None) -> int:
    args = build_parser().parse_args(argv)
    auth = auth or AuthService()
    try:
        if args.command == "create-admin":
            _create_admin(auth, args.username)
        elif args.command == "reset-password":
            _reset_password(auth, args.username)
        elif args.command == "users-exist":
            print("yes" if _users_exist(auth, args.username) else "no")
        else:
            _ensure_dev_user(auth, args.username)
    except (PasswordRejected, PasswordPolicyError) as exc:
        print(exc, file=sys.stderr)
        return PASSWORD_REJECTED
    except (UsernameError, UserExistsError, UserNotFoundError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
