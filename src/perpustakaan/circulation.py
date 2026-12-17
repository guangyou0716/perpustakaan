"""Lending and returns, with the library's lending rules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from perpustakaan.models import Copy, Loan, Member

LOAN_DAYS = 14
MAX_MEMBER_NO = 10
MAX_BARCODE = 20


class CirculationError(Exception):
    """A lend or return that the rules refuse. The message is safe to show to staff."""


def normalise(value: str, limit: int) -> str:
    """Trim, collapse spaces and upper-case a member number or barcode typed at the desk."""
    return " ".join(value.split()).upper()[: limit + 1]


def open_loans_for_member(session: Session, member_id: int) -> list[Loan]:
    return list(
        session.scalars(
            select(Loan)
            .where(Loan.member_id == member_id, Loan.returned_on.is_(None))
            .options(joinedload(Loan.copy).joinedload(Copy.title))
            .order_by(Loan.due_on, Loan.id)
        )
    )


def open_loan_for_copy(session: Session, copy_id: int) -> Loan | None:
    return session.scalar(
        select(Loan)
        .where(Loan.copy_id == copy_id, Loan.returned_on.is_(None))
        .options(joinedload(Loan.member), joinedload(Loan.copy).joinedload(Copy.title))
    )


def find_member(session: Session, member_no: str) -> Member | None:
    return session.scalar(select(Member).where(Member.member_no == member_no))


def find_copy(session: Session, barcode: str) -> Copy | None:
    return session.scalar(
        select(Copy).where(Copy.barcode == barcode).options(joinedload(Copy.title))
    )


@dataclass(frozen=True)
class MemberSummary:
    member_no: str
    name: str
    loan_limit: int
    on_loan: int
    overdue: int

    @property
    def can_borrow(self) -> bool:
        return self.overdue == 0 and self.on_loan < self.loan_limit


def list_members(session: Session, today: date) -> list[MemberSummary]:
    on_loan = func.count(Loan.id)
    overdue = func.count(Loan.id).filter(Loan.due_on < today)
    stmt = (
        select(Member.member_no, Member.name, Member.loan_limit, on_loan, overdue)
        .outerjoin(Loan, (Loan.member_id == Member.id) & Loan.returned_on.is_(None))
        .group_by(Member.id)
        .order_by(Member.member_no)
    )
    return [MemberSummary(*row) for row in session.execute(stmt)]


def lend(session: Session, member_no: str, barcode: str, today: date) -> Loan:
    """Lend the copy with this barcode to the member. Commits on success.

    Refuses if the member or copy is unknown, the copy is already on loan, the member
    has an overdue loan, or the member already has as many loans as their limit.
    The checks and the insert run in one transaction that holds SQLite's write lock
    (BEGIN IMMEDIATE, see db.py); the partial unique index on open loans is the backstop.
    """
    member_no = normalise(member_no, MAX_MEMBER_NO)
    barcode = normalise(barcode, MAX_BARCODE)
    if not member_no or not barcode:
        raise CirculationError("Enter both a member number and a copy barcode.")
    try:
        member = find_member(session, member_no)
        if member is None:
            raise CirculationError(f"No member has the number {member_no}.")
        copy = find_copy(session, barcode)
        if copy is None:
            raise CirculationError(f"No copy has the barcode {barcode}.")
        current = open_loan_for_copy(session, copy.id)
        if current is not None:
            raise CirculationError(
                f"Copy {barcode} is already on loan to {current.member.member_no}, "
                f"due {current.due_on.isoformat()}. Return it first."
            )
        loans = open_loans_for_member(session, member.id)
        overdue = [loan for loan in loans if loan.due_on < today]
        if overdue:
            raise CirculationError(
                f"{member.member_no} has {len(overdue)} overdue "
                f"{'loan' if len(overdue) == 1 else 'loans'} and cannot borrow until "
                f"{'it is' if len(overdue) == 1 else 'they are'} returned."
            )
        if len(loans) >= member.loan_limit:
            raise CirculationError(
                f"{member.member_no} already has {len(loans)} of "
                f"{member.loan_limit} allowed loans."
            )
        loan = Loan(
            copy_id=copy.id,
            member_id=member.id,
            lent_on=today,
            due_on=today + timedelta(days=LOAN_DAYS),
        )
        session.add(loan)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if "loans.copy_id" in str(exc.orig):
            raise CirculationError(
                f"Copy {barcode} is already on loan. Return it first."
            ) from exc
        raise
    except Exception:
        session.rollback()
        raise
    return loan


def return_copy(session: Session, barcode: str, today: date) -> Loan:
    """Record the return of the copy with this barcode. Commits on success."""
    barcode = normalise(barcode, MAX_BARCODE)
    if not barcode:
        raise CirculationError("Enter the barcode of the copy being returned.")
    try:
        copy = find_copy(session, barcode)
        if copy is None:
            raise CirculationError(f"No copy has the barcode {barcode}.")
        loan = open_loan_for_copy(session, copy.id)
        if loan is None:
            raise CirculationError(f"Copy {barcode} is not on loan.")
        if today < loan.lent_on:
            raise CirculationError(
                f"Copy {barcode} was lent on {loan.lent_on.isoformat()}, "
                "which is after today."
            )
        loan.returned_on = today
        session.commit()
    except Exception:
        session.rollback()
        raise
    return loan
