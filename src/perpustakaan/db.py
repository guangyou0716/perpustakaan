"""Engine and schema setup."""

from __future__ import annotations

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from perpustakaan.models import OPEN_LOAN_INDEX_SQL, Base


def make_engine(path: str) -> Engine:
    if path == ":memory:":
        # One shared connection, otherwise every connection gets its own empty database.
        engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
    else:
        engine = create_engine(
            f"sqlite:///{path}",
            connect_args={"check_same_thread": False, "timeout": 10},
        )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record) -> None:
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    @event.listens_for(engine, "begin")
    def _begin_immediate(conn) -> None:
        # Take the write lock when a transaction starts, so a lend's checks and its insert
        # cannot interleave with another lend (SQLite's default BEGIN is deferred).
        conn.exec_driver_sql("BEGIN IMMEDIATE")

    Base.metadata.create_all(engine)
    # create_all does not add new indexes to tables that already exist (databases from I24-1).
    with engine.begin() as conn:
        conn.execute(text(OPEN_LOAN_INDEX_SQL))
    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)
