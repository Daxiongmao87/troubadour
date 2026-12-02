"""Create an account from the command line.

    python -m server.adduser EMAIL              # prompts for the password
    python -m server.adduser EMAIL --password-stdin < secret.txt

The way to make accounts on a server that runs with
``TROUBADOUR_REGISTRATION=closed``. It writes to the same database the
server uses (``TROUBADOUR_DB_PATH``), so run it as the same user and with
the same environment.
"""
from __future__ import annotations

import argparse
import getpass
import sys

from . import onboarding
from .db import StoreError
from .deps import store


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m server.adduser",
                                     description=__doc__.split("\n")[0])
    parser.add_argument("email")
    parser.add_argument("--password-stdin", action="store_true",
                        help="read the password from stdin instead of prompting")
    parser.add_argument("--owner", action="store_true",
                        help="mark the created account as server owner")
    args = parser.parse_args(argv)
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\n")
    else:
        password = getpass.getpass("Password: ")
        if password != getpass.getpass("Again: "):
            print("passwords differ", file=sys.stderr)
            return 1
    try:
        uid = store.create_user(args.email, password,
                                role=("owner" if args.owner else None))
    except StoreError as exc:
        print(f"could not create the account: {exc}", file=sys.stderr)
        return 1
    onboarding.seed(store, uid)
    row = store.get_user(uid)
    print(f"created account {args.email.strip().lower()} (id {uid}, role {row['role']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
