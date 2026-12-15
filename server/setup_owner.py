"""Issue the first owner code before starting the server."""
import argparse
import time

from . import config
from .db import Store, StoreError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--valid-seconds", type=int, required=True,
                        help="how long the new setup code should work")
    args = parser.parse_args()
    if args.valid_seconds <= 0:
        parser.error("choose a positive lifetime in seconds")
    store = Store(config.DB_PATH)
    try:
        token = store.issue_setup(int(time.time()) + args.valid_seconds)
    except StoreError as exc:
        parser.error(str(exc))
    print("Give this one-use code privately to the first owner.")
    print(f"It expires in {args.valid_seconds} seconds. Reissuing replaces the old code.")
    print(token)


if __name__ == "__main__":
    main()
