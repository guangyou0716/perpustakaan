"""Engine and schema setup."""

from __future__ import annotations

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from perpustakaan.models import (
    HOLD_INDEXES_SQL,
    LOAN_COLUMNS_SQL,
    OPEN_LOAN_INDEX_SQL,
    RENEWED_ONCE_TRIGGERS_SQL,
    Base,
)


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
        for idx in HOLD_INDEXES_SQL:
            conn.execute(text(idx))
    _add_renewal_columns(engine)
    with engine.begin() as conn:
        for trigger in RENEWED_ONCE_TRIGGERS_SQL:
            conn.execute(text(trigger))
    return engine


def _add_renewal_columns(engine: Engine) -> None:
    """Add the renewal columns to loans tables made before I24-3. Safe to run again.

    The check and the ALTER run in one BEGIN IMMEDIATE transaction, so two processes starting
    together cannot both try to add the same column.
    """
    with engine.begin() as conn:
        existing = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(loans)")}
        for column, statement in LOAN_COLUMNS_SQL.items():
            if column not in existing:
                conn.exec_driver_sql(statement)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)
