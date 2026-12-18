"""Database tables (SQLAlchemy 2 ORM)."""

from __future__ import annotations

from datetime import date

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Title(Base):
    """A book (or other item) in the catalogue. Its copies are lent one by one."""

    __tablename__ = "titles"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    author: Mapped[str] = mapped_column(String(200))
    isbn: Mapped[str | None] = mapped_column(String(13), unique=True)
    language: Mapped[str] = mapped_column(String(2))  # ms, en, zh, ta
    copies: Mapped[list[Copy]] = relationship(
        back_populates="title", cascade="all, delete-orphan"
    )
    holds: Mapped[list[Hold]] = relationship(
        back_populates="title", cascade="all, delete-orphan"
    )

    __table_args__ = (
        CheckConstraint("language IN ('ms','en','zh','ta')", name="ck_titles_language"),
    )


class Copy(Base):
    """One physical copy of a title, with its own barcode."""

    __tablename__ = "copies"

    id: Mapped[int] = mapped_column(primary_key=True)
    title_id: Mapped[int] = mapped_column(
        ForeignKey("titles.id", ondelete="CASCADE"), index=True
    )
    barcode: Mapped[str] = mapped_column(String(20), unique=True)
    title: Mapped[Title] = relationship(back_populates="copies")
    loans: Mapped[list[Loan]] = relationship(back_populates="copy")


class Member(Base):
    """A library member. member_no is printed on the membership card."""

    __tablename__ = "members"

    id: Mapped[int] = mapped_column(primary_key=True)
    member_no: Mapped[str] = mapped_column(String(10), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    loan_limit: Mapped[int] = mapped_column(default=3)
    loans: Mapped[list[Loan]] = relationship(back_populates="member")
    holds: Mapped[list[Hold]] = relationship(back_populates="member")

    __table_args__ = (
        CheckConstraint("loan_limit BETWEEN 1 AND 20", name="ck_members_loan_limit"),
    )


class Loan(Base):
    """A copy lent to a member. returned_on is NULL while the copy is out."""

    __tablename__ = "loans"

    id: Mapped[int] = mapped_column(primary_key=True)
    copy_id: Mapped[int] = mapped_column(ForeignKey("copies.id"), index=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("members.id"), index=True)
    lent_on: Mapped[date]
    due_on: Mapped[date]
    returned_on: Mapped[date | None]
    # 0 or 1: a loan can be renewed once. renewed_on is the day of that renewal.
    renewed_count: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    renewed_on: Mapped[date | None]
    copy: Mapped[Copy] = relationship(back_populates="loans")
    member: Mapped[Member] = relationship(back_populates="loans")

    __table_args__ = (
        CheckConstraint("due_on >= lent_on", name="ck_loans_due_after_lent"),
        CheckConstraint(
            "returned_on IS NULL OR returned_on >= lent_on",
            name="ck_loans_returned_after_lent",
        ),
        CheckConstraint("renewed_count BETWEEN 0 AND 1", name="ck_loans_renewed_once"),
        # Last line of defence: the database itself refuses a second open loan for one copy.
        Index(
            "uq_loans_open_copy",
            "copy_id",
            unique=True,
            sqlite_where=text("returned_on IS NULL"),
        ),
    )


class Hold(Base):
    """A member's reservation on a title. FIFO per title.

    Statuses:
    - waiting: in the queue for any copy of the title.
    - ready: a specific copy is set aside on the hold shelf until expires_on.
    - fulfilled: the member borrowed the held copy.
    - cancelled: staff cancelled the hold.
    - expired: the ready hold was not picked up by expires_on.
    """

    __tablename__ = "holds"

    id: Mapped[int] = mapped_column(primary_key=True)
    title_id: Mapped[int] = mapped_column(
        ForeignKey("titles.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[int] = mapped_column(ForeignKey("members.id"), index=True)
    copy_id: Mapped[int | None] = mapped_column(ForeignKey("copies.id"), index=True)
    placed_on: Mapped[date]
    status: Mapped[str] = mapped_column(String(12), default="waiting")
    ready_on: Mapped[date | None]
    expires_on: Mapped[date | None]
    closed_on: Mapped[date | None]

    title: Mapped[Title] = relationship(back_populates="holds")
    member: Mapped[Member] = relationship(back_populates="holds")
    copy: Mapped[Copy | None] = relationship()

    __table_args__ = (
        CheckConstraint(
            "status IN ('waiting','ready','fulfilled','cancelled','expired')",
            name="ck_holds_status",
        ),
        CheckConstraint(
            "(status = 'ready' AND copy_id IS NOT NULL AND ready_on IS NOT NULL "
            "AND expires_on IS NOT NULL AND expires_on >= ready_on) OR (status != 'ready')",
            name="ck_holds_ready_fields",
        ),
        Index(
            "uq_holds_active_member_title",
            "title_id",
            "member_id",
            unique=True,
            sqlite_where=text("status IN ('waiting', 'ready')"),
        ),
        Index(
            "uq_holds_ready_copy",
            "copy_id",
            unique=True,
            sqlite_where=text("status = 'ready'"),
        ),
    )


OPEN_LOAN_INDEX_SQL = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_loans_open_copy "
    "ON loans (copy_id) WHERE returned_on IS NULL"
)

HOLD_INDEXES_SQL = (
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_holds_active_member_title "
        "ON holds (title_id, member_id) WHERE status IN ('waiting', 'ready')"
    ),
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_holds_ready_copy "
        "ON holds (copy_id) WHERE status = 'ready'"
    ),
)

# Databases made by I24-1/I24-2 have no renewal columns. create_all does not alter existing
# tables, so they are added on start. SQLite cannot add a table CHECK with ALTER TABLE, so the
# "renewed at most once" rule is enforced on old databases by the two triggers below (which are
# also created on new databases, next to the CHECK).
LOAN_COLUMNS_SQL = {
    "renewed_count": (
        "ALTER TABLE loans ADD COLUMN renewed_count INTEGER NOT NULL DEFAULT 0"
    ),
    "renewed_on": "ALTER TABLE loans ADD COLUMN renewed_on DATE",
}

RENEWED_ONCE_TRIGGERS_SQL = (
    """
    CREATE TRIGGER IF NOT EXISTS trg_loans_renewed_once_insert
    BEFORE INSERT ON loans
    WHEN NEW.renewed_count < 0 OR NEW.renewed_count > 1
    BEGIN
        SELECT RAISE(ABORT, 'a loan can be renewed at most once');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS trg_loans_renewed_once_update
    BEFORE UPDATE OF renewed_count ON loans
    WHEN NEW.renewed_count < 0 OR NEW.renewed_count > 1
         OR NEW.renewed_count < OLD.renewed_count
    BEGIN
        SELECT RAISE(ABORT, 'a loan can be renewed at most once');
    END
    """,
)
