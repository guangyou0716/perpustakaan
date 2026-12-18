"""Catalogue queries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from perpustakaan.circulation import expire_ready_holds
from perpustakaan.models import Copy, Hold, Loan, Title


@dataclass(frozen=True)
class CatalogueRow:
    id: int
    title: str
    author: str
    isbn: str | None
    language: str
    copies: int
    on_loan: int
    held_ready: int = 0
    waiting_holds: int = 0

    @property
    def available(self) -> int:
        return self.copies - self.on_loan - self.held_ready


def search_pattern(q: str) -> str:
    """LIKE pattern matching q anywhere, with LIKE wildcards in q taken literally."""
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def list_titles(
    session: Session, q: str = "", today: date | None = None
) -> list[CatalogueRow]:
    """Titles with their copy counts, optionally filtered by title, author or ISBN."""
    if today is not None:
        expire_ready_holds(session, today)
    open_loans = (
        select(Copy.title_id.label("title_id"), func.count(Loan.id).label("n"))
        .join(Loan, Loan.copy_id == Copy.id)
        .where(Loan.returned_on.is_(None))
        .group_by(Copy.title_id)
        .subquery()
    )
    ready_holds = (
        select(Hold.title_id.label("title_id"), func.count(Hold.id).label("n"))
        .where(Hold.status == "ready")
        .group_by(Hold.title_id)
        .subquery()
    )
    waiting_holds = (
        select(Hold.title_id.label("title_id"), func.count(Hold.id).label("n"))
        .where(Hold.status == "waiting")
        .group_by(Hold.title_id)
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
            func.coalesce(ready_holds.c.n, 0),
            func.coalesce(waiting_holds.c.n, 0),
        )
        .outerjoin(Copy, Copy.title_id == Title.id)
        .outerjoin(open_loans, open_loans.c.title_id == Title.id)
        .outerjoin(ready_holds, ready_holds.c.title_id == Title.id)
        .outerjoin(waiting_holds, waiting_holds.c.title_id == Title.id)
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
