"""Run the server: python -m perpustakaan [--seed] [--db PATH] [--port N]."""

from __future__ import annotations

import argparse

import uvicorn

from perpustakaan.app import create_app


def main() -> None:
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
    args = parser.parse_args()
    uvicorn.run(
        create_app(args.db, seed_demo=args.seed), host=args.host, port=args.port
    )


if __name__ == "__main__":
    main()
