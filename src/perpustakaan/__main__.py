"""Run the server: python -m perpustakaan [--seed] [--db PATH] [--port N] [--dev-staff].

`python -m perpustakaan hash-password` prints a staff password hash for
PERPUSTAKAAN_STAFF_PASSWORD_HASH.
"""

from __future__ import annotations

import argparse
import getpass
import os
import secrets
import sys

import uvicorn

from perpustakaan.app import create_app
from perpustakaan.auth import MIN_PASSWORD_LENGTH, hash_password, valid_hash_format


def hash_password_command() -> int:
    if sys.stdin.isatty():
        password = getpass.getpass("Staff password: ")
        if password != getpass.getpass("Repeat password: "):
            print("The passwords do not match.", file=sys.stderr)
            return 1
    else:
        password = sys.stdin.readline().rstrip("\n")
    if len(password) < MIN_PASSWORD_LENGTH:
        print(
            f"Use a password of at least {MIN_PASSWORD_LENGTH} characters.",
            file=sys.stderr,
        )
        return 1
    print(hash_password(password))
    return 0


def main() -> None:
    if sys.argv[1:2] == ["hash-password"]:
        sys.exit(hash_password_command())
    parser = argparse.ArgumentParser(prog="perpustakaan", description=__doc__)
    parser.add_argument("--db", default="perpustakaan.db", help="SQLite database file")
    parser.add_argument(
        "--host", default="127.0.0.1", help="listen address (default: localhost only)"
    )
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--seed",
        action="store_true",
        help="load a made-up demo library if the database is empty",
    )
    parser.add_argument(
        "--dev-staff",
        action="store_true",
        help="DEV ONLY: allow staff sign-in with a random password printed at startup",
    )
    args = parser.parse_args()

    staff_hash = os.environ.get("PERPUSTAKAAN_STAFF_PASSWORD_HASH") or None
    if args.dev_staff:
        if staff_hash:
            parser.error(
                "--dev-staff cannot be combined with PERPUSTAKAAN_STAFF_PASSWORD_HASH"
            )
        if args.host not in ("127.0.0.1", "localhost", "::1"):
            parser.error("--dev-staff only works when listening on localhost")
        password = secrets.token_urlsafe(9)
        staff_hash = hash_password(password)
        print(
            f"DEV ONLY staff password for this run: {password}",
            file=sys.stderr,
            flush=True,
        )
    elif staff_hash and not valid_hash_format(staff_hash):
        parser.error(
            "PERPUSTAKAAN_STAFF_PASSWORD_HASH is not a hash made by "
            "'python -m perpustakaan hash-password'"
        )
    elif not staff_hash:
        print(
            "Staff sign-in is not set up: desk and members pages are locked. "
            "See the README (PERPUSTAKAAN_STAFF_PASSWORD_HASH or --dev-staff).",
            file=sys.stderr,
            flush=True,
        )
    uvicorn.run(
        create_app(args.db, seed_demo=args.seed, staff_password_hash=staff_hash),
        host=args.host,
        port=args.port,
    )


if __name__ == "__main__":
    main()
