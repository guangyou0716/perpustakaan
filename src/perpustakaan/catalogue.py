"""Catalogue queries."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from perpustakaan.models import Copy, Loan, Title


@dataclass(frozen=True)
class CatalogueRow:
    id: int
    title: str
    author: str
    isbn: str | None
    language: str
    copies: int
    on_loan: int

    @property
    def available(self) -> int:
        return self.copies - self.on_loan


def search_pattern(q: str) -> str:
    """LIKE pattern matching q anywhere, with LIKE wildcards in q taken literally."""
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def list_titles(session: Session, q: str = "") -> list[CatalogueRow]:
    """Titles with their copy counts, optionally filtered by title, author or ISBN."""
    open_loans = (
        select(Copy.title_id.label("title_id"), func.count(Loan.id).label("n"))
        .join(Loan, Loan.copy_id == Copy.id)
        .where(Loan.returned_on.is_(None))
        .group_by(Copy.title_id)
        .subquery()
    )
    stmt = (
        select(
            Title.id,
            Title.title,
            Title.author,
            Title.isbn,
            Title.language,
            func.count(func.distinct(Copy.id)),
            func.coalesce(open_loans.c.n, 0),
        )
        .outerjoin(Copy, Copy.title_id == Title.id)
        .outerjoin(open_loans, open_loans.c.title_id == Title.id)
        .group_by(Title.id)
        .order_by(func.lower(Title.title), Title.id)
    )
    q = " ".join(q.split())
    if q:
        pat = search_pattern(q)
        stmt = stmt.where(
            Title.title.ilike(pat, escape="\\")
            | Title.author.ilike(pat, escape="\\")
            | Title.isbn.ilike(pat, escape="\\")
        )
    return [CatalogueRow(*row) for row in session.execute(stmt)]
