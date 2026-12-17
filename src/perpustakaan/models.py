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
    copy: Mapped[Copy] = relationship(back_populates="loans")
    member: Mapped[Member] = relationship(back_populates="loans")

    __table_args__ = (
        CheckConstraint("due_on >= lent_on", name="ck_loans_due_after_lent"),
        CheckConstraint(
            "returned_on IS NULL OR returned_on >= lent_on",
            name="ck_loans_returned_after_lent",
        ),
        # Last line of defence: the database itself refuses a second open loan for one copy.
        Index(
            "uq_loans_open_copy",
            "copy_id",
            unique=True,
            sqlite_where=text("returned_on IS NULL"),
        ),
    )


OPEN_LOAN_INDEX_SQL = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_loans_open_copy "
    "ON loans (copy_id) WHERE returned_on IS NULL"
)
