"""Lending, returns, renewals and holds, with the library's circulation rules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from perpustakaan.models import Copy, Hold, Loan, Member, Title

LOAN_DAYS = 14
RENEWAL_DAYS = 7
MAX_RENEWALS = 1
HOLD_READY_DAYS = 3
MAX_MEMBER_NO = 10
MAX_BARCODE = 20


class CirculationError(Exception):
    """A circulation action that the rules refuse. The message is safe to show to staff."""

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        params: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.params = params or {}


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


def find_title(session: Session, title_id: int) -> Title | None:
    return session.scalar(
        select(Title).where(Title.id == title_id).options(joinedload(Title.copies))
    )


def ready_hold_for_copy(session: Session, copy_id: int) -> Hold | None:
    return session.scalar(
        select(Hold)
        .where(Hold.copy_id == copy_id, Hold.status == "ready")
        .options(
            joinedload(Hold.member),
            joinedload(Hold.title),
            joinedload(Hold.copy),
        )
    )


def _promote_next_hold(
    session: Session, title_id: int, copy_id: int, today: date
) -> Hold | None:
    """Assign copy_id to the oldest waiting hold on title_id (FIFO)."""
    next_hold = session.scalar(
        select(Hold)
        .where(Hold.title_id == title_id, Hold.status == "waiting")
        .options(joinedload(Hold.member), joinedload(Hold.title))
        .order_by(Hold.placed_on, Hold.id)
        .limit(1)
    )
    if next_hold is None:
        return None
    next_hold.status = "ready"
    next_hold.copy_id = copy_id
    next_hold.ready_on = today
    next_hold.expires_on = today + timedelta(days=HOLD_READY_DAYS)
    session.flush()
    return next_hold


def _expire_ready_holds(session: Session, today: date) -> int:
    """Expire ready holds whose pickup window ended before today (same transaction).

    When a ready hold expires, its copy is offered to the next waiting hold on that
    title (FIFO), or returns to the shelf if nobody else is waiting.
    """
    expired = list(
        session.scalars(
            select(Hold)
            .where(Hold.status == "ready", Hold.expires_on < today)
            .order_by(Hold.expires_on, Hold.id)
        )
    )
    if not expired:
        return 0
    for hold in expired:
        freed_copy_id = hold.copy_id
        hold.status = "expired"
        hold.closed_on = today
        hold.copy_id = None
        session.flush()
        if (
            freed_copy_id is not None
            and open_loan_for_copy(session, freed_copy_id) is None
        ):
            _promote_next_hold(session, hold.title_id, freed_copy_id, today)
    return len(expired)


def expire_ready_holds(session: Session, today: date) -> int:
    """Expire overdue ready holds and commit if any changed."""
    try:
        count = _expire_ready_holds(session, today)
        if count:
            session.commit()
    except Exception:
        session.rollback()
        raise
    return count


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

    Refuses if the member or copy is unknown, the copy is already on loan, the copy is
    reserved on the hold shelf for another member, another member is waiting in the hold
    queue for an unheld copy of the title, the member has an overdue loan, or the member
    already has as many loans as their limit.
    The checks and the insert run in one transaction that holds SQLite's write lock
    (BEGIN IMMEDIATE, see db.py); the partial unique index on open loans is the backstop.
    """
    member_no = normalise(member_no, MAX_MEMBER_NO)
    barcode = normalise(barcode, MAX_BARCODE)
    if not member_no or not barcode:
        raise CirculationError(
            "Enter both a member number and a copy barcode.",
            code="err.missing_member_and_barcode",
        )
    try:
        _expire_ready_holds(session, today)
        member = find_member(session, member_no)
        if member is None:
            raise CirculationError(
                f"No member has the number {member_no}.",
                code="err.member_not_found",
                params={"member_no": member_no},
            )
        copy = find_copy(session, barcode)
        if copy is None:
            raise CirculationError(
                f"No copy has the barcode {barcode}.",
                code="err.copy_not_found",
                params={"barcode": barcode},
            )
        current = open_loan_for_copy(session, copy.id)
        if current is not None:
            raise CirculationError(
                f"Copy {barcode} is already on loan to {current.member.member_no}, "
                f"due {current.due_on.isoformat()}. Return it first.",
                code="err.copy_already_on_loan_detail",
                params={
                    "barcode": barcode,
                    "member_no": current.member.member_no,
                    "due": current.due_on.isoformat(),
                },
            )
        ready_hold = ready_hold_for_copy(session, copy.id)
        member_waiting_hold: Hold | None = None
        if ready_hold is not None:
            if ready_hold.member_id != member.id:
                assert ready_hold.expires_on is not None
                raise CirculationError(
                    f"Copy {barcode} is on the hold shelf for "
                    f"{ready_hold.member.member_no} until "
                    f"{ready_hold.expires_on.isoformat()}.",
                    code="err.copy_on_hold_shelf",
                    params={
                        "barcode": barcode,
                        "member_no": ready_hold.member.member_no,
                        "expires": ready_hold.expires_on.isoformat(),
                    },
                )
        else:
            first_wait = session.scalar(
                select(Hold)
                .where(Hold.title_id == copy.title_id, Hold.status == "waiting")
                .options(joinedload(Hold.member))
                .order_by(Hold.placed_on, Hold.id)
                .limit(1)
            )
            if first_wait is not None:
                if first_wait.member_id == member.id:
                    member_waiting_hold = first_wait
                else:
                    raise CirculationError(
                        f"Someone is waiting for {copy.title.title} "
                        f"({first_wait.member.member_no}).",
                        code="err.waiting_hold_first",
                        params={
                            "title": copy.title.title,
                            "member_no": first_wait.member.member_no,
                        },
                    )
        loans = open_loans_for_member(session, member.id)
        overdue = [loan for loan in loans if loan.due_on < today]
        if overdue:
            raise CirculationError(
                f"{member.member_no} has {len(overdue)} overdue "
                f"{'loan' if len(overdue) == 1 else 'loans'} and cannot borrow until "
                f"{'it is' if len(overdue) == 1 else 'they are'} returned.",
                code="err.member_overdue_one"
                if len(overdue) == 1
                else "err.member_overdue_many",
                params={"member_no": member.member_no, "count": len(overdue)},
            )
        if len(loans) >= member.loan_limit:
            raise CirculationError(
                f"{member.member_no} already has {len(loans)} of "
                f"{member.loan_limit} allowed loans.",
                code="err.member_at_limit",
                params={
                    "member_no": member.member_no,
                    "count": len(loans),
                    "limit": member.loan_limit,
                },
            )
        loan = Loan(
            copy_id=copy.id,
            member_id=member.id,
            lent_on=today,
            due_on=today + timedelta(days=LOAN_DAYS),
        )
        session.add(loan)
        if ready_hold is not None:
            ready_hold.status = "fulfilled"
            ready_hold.closed_on = today
        elif member_waiting_hold is not None:
            member_waiting_hold.status = "fulfilled"
            member_waiting_hold.copy_id = copy.id
            member_waiting_hold.closed_on = today
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if "loans.copy_id" in str(exc.orig):
            raise CirculationError(
                f"Copy {barcode} is already on loan. Return it first.",
                code="err.copy_already_on_loan",
                params={"barcode": barcode},
            ) from exc
        raise
    except Exception:
        session.rollback()
        raise
    return loan


def return_copy(session: Session, barcode: str, today: date) -> Loan:
    """Record the return of the copy with this barcode. Commits on success.

    If anyone is waiting for the title, the returned copy is placed on the hold shelf
    for the oldest waiting hold (FIFO) and expires after 3 days.
    """
    barcode = normalise(barcode, MAX_BARCODE)
    if not barcode:
        raise CirculationError(
            "Enter the barcode of the copy being returned.",
            code="err.missing_return_barcode",
        )
    try:
        _expire_ready_holds(session, today)
        copy = find_copy(session, barcode)
        if copy is None:
            raise CirculationError(
                f"No copy has the barcode {barcode}.",
                code="err.copy_not_found",
                params={"barcode": barcode},
            )
        loan = open_loan_for_copy(session, copy.id)
        if loan is None:
            raise CirculationError(
                f"Copy {barcode} is not on loan.",
                code="err.copy_not_on_loan",
                params={"barcode": barcode},
            )
        if today < loan.lent_on:
            raise CirculationError(
                f"Copy {barcode} was lent on {loan.lent_on.isoformat()}, "
                "which is after today.",
                code="err.return_before_lent",
                params={"barcode": barcode, "lent_on": loan.lent_on.isoformat()},
            )
        loan.returned_on = today
        session.flush()
        _promote_next_hold(session, copy.title_id, copy.id, today)
        session.commit()
    except Exception:
        session.rollback()
        raise
    return loan


def title_has_waiting_holds(session: Session, title_id: int) -> bool:
    """Whether someone is waiting in the hold queue for this title."""
    return (
        session.scalar(
            select(Hold.id)
            .where(Hold.title_id == title_id, Hold.status == "waiting")
            .limit(1)
        )
        is not None
    )


def renew(session: Session, barcode: str, today: date) -> Loan:
    """Renew the open loan of the copy with this barcode. Commits on success.

    The new due date is the current due date + 7 days. A loan can be renewed once.
    Refused if the copy is unknown or not on loan (already returned), if the loan is
    overdue (due date before today; due today is not overdue), if it was already renewed,
    or if someone is waiting for the title. Runs in one transaction that holds SQLite's
    write lock (BEGIN IMMEDIATE); the renewed_count CHECK/triggers are the backstop.
    """
    barcode = normalise(barcode, MAX_BARCODE)
    if not barcode:
        raise CirculationError(
            "Enter the barcode of the copy to renew.",
            code="err.missing_renew_barcode",
        )
    try:
        _expire_ready_holds(session, today)
        copy = find_copy(session, barcode)
        if copy is None:
            raise CirculationError(
                f"No copy has the barcode {barcode}.",
                code="err.copy_not_found",
                params={"barcode": barcode},
            )
        loan = open_loan_for_copy(session, copy.id)
        if loan is None:
            raise CirculationError(
                f"Copy {barcode} is not on loan, so it cannot be renewed.",
                code="err.renew_not_on_loan",
                params={"barcode": barcode},
            )
        if loan.due_on < today:
            days = (today - loan.due_on).days
            raise CirculationError(
                f"Copy {barcode} is {days} {'day' if days == 1 else 'days'} overdue "
                f"(due {loan.due_on.isoformat()}) and cannot be renewed. Return it first.",
                code="err.renew_overdue_one" if days == 1 else "err.renew_overdue_many",
                params={
                    "barcode": barcode,
                    "days": days,
                    "due": loan.due_on.isoformat(),
                },
            )
        if loan.renewed_count >= MAX_RENEWALS:
            when = (
                f" on {loan.renewed_on.isoformat()}"
                if loan.renewed_on is not None
                else ""
            )
            raise CirculationError(
                f"Copy {barcode} was already renewed{when}. A loan can be renewed once.",
                code="err.renew_already_on" if loan.renewed_on else "err.renew_already",
                params={
                    "barcode": barcode,
                    **(
                        {"renewed_on": loan.renewed_on.isoformat()}
                        if loan.renewed_on
                        else {}
                    ),
                },
            )
        if title_has_waiting_holds(session, copy.title_id):
            raise CirculationError(
                f"Someone is waiting for {copy.title.title}, so copy {barcode} "
                "cannot be renewed.",
                code="err.renew_waiting_hold",
                params={"title": copy.title.title, "barcode": barcode},
            )
        loan.due_on = loan.due_on + timedelta(days=RENEWAL_DAYS)
        loan.renewed_count = loan.renewed_count + 1
        loan.renewed_on = today
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise CirculationError(
            f"Copy {barcode} cannot be renewed: a loan can be renewed once.",
            code="err.renew_once_limit",
            params={"barcode": barcode},
        ) from exc
    except Exception:
        session.rollback()
        raise
    return loan


def place_hold(session: Session, member_no: str, title_id: int, today: date) -> Hold:
    """Place a waiting hold on title_id for member_no. Commits on success.

    Refuses if the member or title is unknown, the title has no copies, a copy is
    currently available on the shelf, the member already holds this title, or the
    member already has a copy of this title on loan.
    """
    member_no = normalise(member_no, MAX_MEMBER_NO)
    if not member_no:
        raise CirculationError(
            "Enter a member number.",
            code="err.missing_member_no",
        )
    try:
        _expire_ready_holds(session, today)
        member = find_member(session, member_no)
        if member is None:
            raise CirculationError(
                f"No member has the number {member_no}.",
                code="err.member_not_found",
                params={"member_no": member_no},
            )
        title = find_title(session, title_id)
        if title is None:
            raise CirculationError(
                "That title was not found.",
                code="err.title_not_found",
            )
        if not title.copies:
            raise CirculationError(
                f"{title.title} has no copies to hold.",
                code="err.title_no_copies",
                params={"title": title.title},
            )
        existing = session.scalar(
            select(Hold)
            .where(
                Hold.title_id == title.id,
                Hold.member_id == member.id,
                Hold.status.in_(("waiting", "ready")),
            )
            .limit(1)
        )
        if existing is not None:
            if existing.status == "ready" and existing.expires_on is not None:
                raise CirculationError(
                    f"{member.member_no} already has a copy of {title.title} ready on "
                    f"the hold shelf (until {existing.expires_on.isoformat()}).",
                    code="err.hold_already_ready",
                    params={
                        "member_no": member.member_no,
                        "title": title.title,
                        "expires": existing.expires_on.isoformat(),
                    },
                )
            raise CirculationError(
                f"{member.member_no} already has a hold on {title.title}.",
                code="err.hold_already_waiting",
                params={"member_no": member.member_no, "title": title.title},
            )
        has_loan = session.scalar(
            select(Loan.id)
            .join(Copy, Loan.copy_id == Copy.id)
            .where(
                Copy.title_id == title.id,
                Loan.member_id == member.id,
                Loan.returned_on.is_(None),
            )
            .limit(1)
        )
        if has_loan is not None:
            raise CirculationError(
                f"{member.member_no} already has a copy of {title.title} on loan.",
                code="err.hold_already_on_loan",
                params={"member_no": member.member_no, "title": title.title},
            )
        # Check if any copy of this title is on the open shelf right now.
        busy_loan_ids = set(
            session.scalars(
                select(Loan.copy_id)
                .join(Copy, Loan.copy_id == Copy.id)
                .where(Copy.title_id == title.id, Loan.returned_on.is_(None))
            )
        )
        busy_hold_ids = set(
            session.scalars(
                select(Hold.copy_id).where(
                    Hold.title_id == title.id,
                    Hold.status == "ready",
                    Hold.copy_id.is_not(None),
                )
            )
        )
        shelf_copy = next(
            (
                c
                for c in sorted(title.copies, key=lambda c: c.barcode)
                if c.id not in busy_loan_ids and c.id not in busy_hold_ids
            ),
            None,
        )
        if shelf_copy is not None:
            raise CirculationError(
                f"Copy {shelf_copy.barcode} of {title.title} is on the shelf. "
                "Lend it directly instead of placing a hold.",
                code="err.hold_copy_on_shelf",
                params={"barcode": shelf_copy.barcode, "title": title.title},
            )
        hold = Hold(
            title_id=title.id,
            member_id=member.id,
            placed_on=today,
            status="waiting",
        )
        session.add(hold)
        session.commit()
        session.refresh(hold)
        # Load relationships for callers after commit.
        hold.title  # noqa: B018
        hold.member  # noqa: B018
    except IntegrityError as exc:
        session.rollback()
        raise CirculationError(
            f"{member_no} already has an active hold on this title.",
            code="err.hold_already_active",
            params={"member_no": member_no},
        ) from exc
    except Exception:
        session.rollback()
        raise
    return hold


def cancel_hold(
    session: Session, hold_id: int, today: date
) -> tuple[Hold, Hold | None]:
    """Cancel an active (waiting or ready) hold. Commits on success.

    Returns (cancelled_hold, promoted_hold_or_None). If the cancelled hold had a copy
    on the hold shelf, that copy is promoted to the next waiting hold on the title.
    """
    try:
        _expire_ready_holds(session, today)
        hold = session.scalar(
            select(Hold)
            .where(Hold.id == hold_id)
            .options(
                joinedload(Hold.title),
                joinedload(Hold.member),
                joinedload(Hold.copy),
            )
        )
        if hold is None:
            raise CirculationError(
                "That hold was not found.",
                code="err.hold_not_found",
            )
        if hold.status not in ("waiting", "ready"):
            raise CirculationError(
                f"That hold is already {hold.status}.",
                code="err.hold_already_closed",
                params={"status": hold.status},
            )
        freed_copy_id = hold.copy_id if hold.status == "ready" else None
        hold.status = "cancelled"
        hold.closed_on = today
        hold.copy_id = None
        session.flush()
        promoted: Hold | None = None
        if freed_copy_id is not None:
            promoted = _promote_next_hold(session, hold.title_id, freed_copy_id, today)
            if promoted is not None:
                promoted.copy  # noqa: B018
                promoted.member  # noqa: B018
        session.commit()
    except Exception:
        session.rollback()
        raise
    return hold, promoted


@dataclass(frozen=True)
class HoldRow:
    hold_id: int
    title_id: int
    title: str
    member_no: str
    member_name: str
    status: str
    placed_on: date
    barcode: str | None
    ready_on: date | None
    expires_on: date | None
    position: int | None


def _waiting_positions(session: Session) -> dict[int, int]:
    """Map waiting hold.id -> 1-based FIFO position within its title."""
    rows = session.execute(
        select(Hold.id, Hold.title_id)
        .where(Hold.status == "waiting")
        .order_by(Hold.title_id, Hold.placed_on, Hold.id)
    )
    positions: dict[int, int] = {}
    counts: dict[int, int] = {}
    for hold_id, title_id in rows:
        pos = counts.get(title_id, 0) + 1
        counts[title_id] = pos
        positions[hold_id] = pos
    return positions


def list_active_holds(
    session: Session, today: date
) -> tuple[list[HoldRow], list[HoldRow]]:
    """Return (ready_holds, waiting_holds) after expiring any past-due ready holds."""
    expire_ready_holds(session, today)
    positions = _waiting_positions(session)
    ready_stmt = (
        select(Hold)
        .where(Hold.status == "ready")
        .options(
            joinedload(Hold.title),
            joinedload(Hold.member),
            joinedload(Hold.copy),
        )
        .order_by(Hold.expires_on, Hold.id)
    )
    waiting_stmt = (
        select(Hold)
        .join(Title, Hold.title_id == Title.id)
        .where(Hold.status == "waiting")
        .options(joinedload(Hold.title), joinedload(Hold.member))
        .order_by(func.lower(Title.title), Hold.placed_on, Hold.id)
    )
    ready_rows = [
        HoldRow(
            hold_id=h.id,
            title_id=h.title_id,
            title=h.title.title,
            member_no=h.member.member_no,
            member_name=h.member.name,
            status=h.status,
            placed_on=h.placed_on,
            barcode=h.copy.barcode if h.copy else None,
            ready_on=h.ready_on,
            expires_on=h.expires_on,
            position=None,
        )
        for h in session.scalars(ready_stmt)
    ]
    waiting_rows = [
        HoldRow(
            hold_id=h.id,
            title_id=h.title_id,
            title=h.title.title,
            member_no=h.member.member_no,
            member_name=h.member.name,
            status=h.status,
            placed_on=h.placed_on,
            barcode=None,
            ready_on=None,
            expires_on=None,
            position=positions.get(h.id),
        )
        for h in session.scalars(waiting_stmt)
    ]
    return ready_rows, waiting_rows


def active_holds_for_member(
    session: Session, member_id: int, today: date
) -> list[HoldRow]:
    """Active holds (ready first, then waiting) for one member."""
    expire_ready_holds(session, today)
    positions = _waiting_positions(session)
    stmt = (
        select(Hold)
        .where(Hold.member_id == member_id, Hold.status.in_(("ready", "waiting")))
        .options(
            joinedload(Hold.title),
            joinedload(Hold.member),
            joinedload(Hold.copy),
        )
        .order_by(Hold.status, Hold.placed_on, Hold.id)
    )
    return [
        HoldRow(
            hold_id=h.id,
            title_id=h.title_id,
            title=h.title.title,
            member_no=h.member.member_no,
            member_name=h.member.name,
            status=h.status,
            placed_on=h.placed_on,
            barcode=h.copy.barcode if h.copy else None,
            ready_on=h.ready_on,
            expires_on=h.expires_on,
            position=positions.get(h.id) if h.status == "waiting" else None,
        )
        for h in session.scalars(stmt)
    ]


def count_active_holds(session: Session, today: date) -> int:
    expire_ready_holds(session, today)
    return (
        session.scalar(
            select(func.count(Hold.id)).where(Hold.status.in_(("waiting", "ready")))
        )
        or 0
    )


@dataclass(frozen=True)
class OverdueLoan:
    loan_id: int
    member_no: str
    member_name: str
    barcode: str
    title: str
    lent_on: date
    due_on: date
    days_overdue: int
    renewed: bool


def overdue_loans(session: Session, today: date) -> list[OverdueLoan]:
    """Open loans whose due date is before today, most overdue first."""
    stmt = (
        select(Loan)
        .where(Loan.returned_on.is_(None), Loan.due_on < today)
        .options(joinedload(Loan.member), joinedload(Loan.copy).joinedload(Copy.title))
        .order_by(Loan.due_on, Loan.id)
    )
    return [
        OverdueLoan(
            loan_id=loan.id,
            member_no=loan.member.member_no,
            member_name=loan.member.name,
            barcode=loan.copy.barcode,
            title=loan.copy.title.title,
            lent_on=loan.lent_on,
            due_on=loan.due_on,
            days_overdue=(today - loan.due_on).days,
            renewed=loan.renewed_count > 0,
        )
        for loan in session.scalars(stmt)
    ]


def count_overdue(session: Session, today: date) -> int:
    return (
        session.scalar(
            select(func.count(Loan.id)).where(
                Loan.returned_on.is_(None), Loan.due_on < today
            )
        )
        or 0
    )
