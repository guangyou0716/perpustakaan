"""Run the server: python -m perpustakaan [--seed] [--db PATH] [--port N] [--dev-staff].

Subcommands:
- `python -m perpustakaan hash-password` prints a staff password hash for
  PERPUSTAKAAN_STAFF_PASSWORD_HASH.
- `python -m perpustakaan healthcheck [--url URL] [--timeout S]` checks /healthz
  and exits 0 when the server replies `ok` (used by Docker HEALTHCHECK).
"""

from __future__ import annotations

import argparse
import getpass
import os
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request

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


def healthcheck_command(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="perpustakaan healthcheck",
        description="Check the /healthz endpoint and exit 0 when ok.",
    )
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000/healthz",
        help="healthz URL to check",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=3.0,
        help="request timeout in seconds (must be > 0)",
    )
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        print("timeout must be > 0", file=sys.stderr)
        return 1
    parsed = urllib.parse.urlparse(args.url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        print("healthcheck URL must be http or https", file=sys.stderr)
        return 1
    try:
        with urllib.request.urlopen(args.url, timeout=args.timeout) as resp:
            body = resp.read(64).decode("utf-8", errors="replace").strip()
            if resp.status == 200 and body == "ok":
                return 0
            print(
                f"unhealthy response: status={resp.status} body={body!r}",
                file=sys.stderr,
            )
            return 1
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"healthcheck failed: {exc}", file=sys.stderr)
        return 1


def main() -> None:
    if sys.argv[1:2] == ["hash-password"]:
        sys.exit(hash_password_command())
    if sys.argv[1:2] == ["healthcheck"]:
        sys.exit(healthcheck_command(sys.argv[2:]))
    parser = argparse.ArgumentParser(prog="perpustakaan", description=__doc__)
    parser.add_argument(
        "--db",
        default=os.environ.get("PERPUSTAKAAN_DB") or "perpustakaan.db",
        help="SQLite database file (default: PERPUSTAKAAN_DB or perpustakaan.db)",
    )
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
