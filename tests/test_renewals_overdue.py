from __future__ import annotations

import re
import sqlite3
import threading
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from perpustakaan import auth
from perpustakaan.app import create_app
from perpustakaan.circulation import (
    CirculationError,
    count_overdue,
    lend,
    overdue_loans,
    renew,
    return_copy,
)
from perpustakaan.db import make_engine, make_session_factory
from perpustakaan.models import Copy, Loan, Member, Title

TODAY = date(2026, 6, 1)
PASSWORD = "renew-test-password"


@pytest.fixture(scope="module")
def password_hash() -> str:
    return auth.hash_password(PASSWORD)


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "library.db")


def fill(factory) -> None:
    with factory() as s:
        for n in range(1, 7):
            t = Title(title=f"Book {n}", author="A. Writer", isbn=None, language="en")
            t.copies = [Copy(barcode=f"C{n:03d}-1"), Copy(barcode=f"C{n:03d}-2")]
            s.add(t)
        s.add_all(
            [
                Member(member_no="M0001", name="Member One"),
                Member(member_no="M0002", name="Member Two"),
                Member(member_no="M0003", name="Member Three"),
            ]
        )
        s.commit()


@pytest.fixture
def sessions(db_path):
    engine = make_engine(db_path)
    factory = make_session_factory(engine)
    fill(factory)
    yield factory
    engine.dispose()


def loan_of(sessions, barcode: str) -> Loan:
    with sessions() as s:
        copy = s.scalar(select(Copy).where(Copy.barcode == barcode))
        loan = s.scalar(
            select(Loan)
            .where(Loan.copy_id == copy.id)
            .order_by(Loan.id.desc())
            .limit(1)
        )
        s.expunge(loan)
        return loan


# ---- renewal rules ---------------------------------------------------------


def test_renew_adds_7_days_to_current_due_date(sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)  # due 2026-06-15
        loan = renew(s, "c001-1", TODAY + timedelta(days=5))
        assert loan.due_on == TODAY + timedelta(days=21)
        assert loan.renewed_count == 1
        assert loan.renewed_on == TODAY + timedelta(days=5)
        assert loan.returned_on is None


def test_renew_on_due_day_is_allowed(sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
        loan = renew(s, "C001-1", TODAY + timedelta(days=14))  # due today: not overdue
        assert loan.due_on == TODAY + timedelta(days=21)


def test_second_renewal_rejected(sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
        renew(s, "C001-1", TODAY + timedelta(days=2))
        with pytest.raises(CirculationError, match="already renewed on 2026-06-03"):
            renew(s, "C001-1", TODAY + timedelta(days=10))
    loan = loan_of(sessions, "C001-1")
    assert loan.due_on == TODAY + timedelta(days=21)
    assert loan.renewed_count == 1


def test_database_refuses_more_than_one_renewal(sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
        renew(s, "C001-1", TODAY)
    for value in (2, -1):
        with sessions() as s:
            with pytest.raises(IntegrityError, match="renewed at most once"):
                s.execute(text("UPDATE loans SET renewed_count = :v"), {"v": value})
            s.rollback()
    with sessions() as s:  # a renewal cannot be undone to allow another one
        with pytest.raises(IntegrityError, match="renewed at most once"):
            s.execute(text("UPDATE loans SET renewed_count = 0"))
        s.rollback()
    with sessions() as s:
        copy = s.scalar(select(Copy).where(Copy.barcode == "C002-1"))
        member = s.scalar(select(Member).where(Member.member_no == "M0002"))
        s.add(
            Loan(
                copy_id=copy.id,
                member_id=member.id,
                lent_on=TODAY,
                due_on=TODAY + timedelta(days=14),
                renewed_count=2,
            )
        )
        with pytest.raises(IntegrityError, match="renewed at most once"):
            s.commit()
        s.rollback()
    assert loan_of(sessions, "C001-1").renewed_count == 1


def test_returned_loan_cannot_be_renewed(sessions):
    with sessions() as s:
        with pytest.raises(CirculationError, match="is not on loan"):
            renew(s, "C001-1", TODAY)
        lend(s, "M0001", "C001-1", TODAY)
        return_copy(s, "C001-1", TODAY + timedelta(days=1))
        with pytest.raises(CirculationError, match="is not on loan"):
            renew(s, "C001-1", TODAY + timedelta(days=2))
        with pytest.raises(CirculationError, match="No copy has the barcode"):
            renew(s, "C999-1", TODAY)
        with pytest.raises(CirculationError, match="Enter the barcode"):
            renew(s, "  ", TODAY)
    loan = loan_of(sessions, "C001-1")
    assert loan.renewed_count == 0
    assert loan.due_on == TODAY + timedelta(days=14)


def test_overdue_loan_cannot_be_renewed(sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY - timedelta(days=16))  # due 2 days ago
        with pytest.raises(CirculationError, match="2 days overdue"):
            renew(s, "C001-1", TODAY)
        lend(s, "M0002", "C002-1", TODAY - timedelta(days=15))  # due yesterday
        with pytest.raises(CirculationError, match="1 day overdue"):
            renew(s, "C002-1", TODAY)
    assert loan_of(sessions, "C001-1").due_on == TODAY - timedelta(days=2)
    assert loan_of(sessions, "C001-1").renewed_count == 0


def test_renewed_loan_can_become_overdue_and_blocks_borrowing(sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
        renew(s, "C001-1", TODAY)
        later = TODAY + timedelta(days=22)  # new due date was day 21
        assert count_overdue(s, later) == 1
        with pytest.raises(CirculationError, match="overdue"):
            lend(s, "M0001", "C002-1", later)


def test_hold_hook_blocks_renewal(sessions, monkeypatch):
    monkeypatch.setattr(
        "perpustakaan.circulation.title_has_waiting_holds", lambda s, title_id: True
    )
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
        with pytest.raises(CirculationError, match="Someone is waiting for Book 1"):
            renew(s, "C001-1", TODAY)
    assert loan_of(sessions, "C001-1").renewed_count == 0


def test_concurrent_renewals_only_one_succeeds(db_path, sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
    engine = make_engine(db_path)
    factory = make_session_factory(engine)
    results: list[str] = []
    barrier = threading.Barrier(6)

    def worker() -> None:
        with factory() as s:
            barrier.wait()
            try:
                renew(s, "C001-1", TODAY + timedelta(days=1))
                results.append("ok")
            except CirculationError:
                results.append("refused")

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    engine.dispose()
    assert results.count("ok") == 1
    loan = loan_of(sessions, "C001-1")
    assert loan.renewed_count == 1
    assert loan.due_on == TODAY + timedelta(days=21)


# ---- migration of I24-1 / I24-2 databases ----------------------------------

I24_2_SCHEMA = """
CREATE TABLE titles (
    id INTEGER NOT NULL PRIMARY KEY, title VARCHAR(200) NOT NULL,
    author VARCHAR(200) NOT NULL, isbn VARCHAR(13), language VARCHAR(2) NOT NULL,
    CONSTRAINT ck_titles_language CHECK (language IN ('ms','en','zh','ta')),
    UNIQUE (isbn));
CREATE TABLE copies (
    id INTEGER NOT NULL PRIMARY KEY,
    title_id INTEGER NOT NULL REFERENCES titles (id) ON DELETE CASCADE,
    barcode VARCHAR(20) NOT NULL, UNIQUE (barcode));
CREATE TABLE members (
    id INTEGER NOT NULL PRIMARY KEY, member_no VARCHAR(10) NOT NULL,
    name VARCHAR(100) NOT NULL, loan_limit INTEGER NOT NULL,
    CONSTRAINT ck_members_loan_limit CHECK (loan_limit BETWEEN 1 AND 20),
    UNIQUE (member_no));
CREATE TABLE loans (
    id INTEGER NOT NULL PRIMARY KEY,
    copy_id INTEGER NOT NULL REFERENCES copies (id),
    member_id INTEGER NOT NULL REFERENCES members (id),
    lent_on DATE NOT NULL, due_on DATE NOT NULL, returned_on DATE,
    CONSTRAINT ck_loans_due_after_lent CHECK (due_on >= lent_on),
    CONSTRAINT ck_loans_returned_after_lent
        CHECK (returned_on IS NULL OR returned_on >= lent_on));
CREATE INDEX ix_copies_title_id ON copies (title_id);
CREATE INDEX ix_loans_copy_id ON loans (copy_id);
CREATE INDEX ix_loans_member_id ON loans (member_id);
CREATE UNIQUE INDEX uq_loans_open_copy ON loans (copy_id) WHERE returned_on IS NULL;
INSERT INTO titles VALUES (1, 'Old Book', 'A. Writer', NULL, 'en');
INSERT INTO copies VALUES (1, 1, 'C001-1'), (2, 1, 'C001-2'), (3, 1, 'C001-3');
INSERT INTO members VALUES (1, 'M0001', 'Member One', 3), (2, 'M0002', 'Member Two', 3);
INSERT INTO loans (id, copy_id, member_id, lent_on, due_on, returned_on) VALUES
    (1, 1, 1, '2026-05-25', '2026-06-08', NULL),
    (2, 2, 2, '2026-05-01', '2026-05-15', NULL),
    (3, 3, 1, '2026-04-01', '2026-04-15', '2026-04-10');
"""


def make_old_db(path: str, with_index: bool = True) -> None:
    con = sqlite3.connect(path)
    script = I24_2_SCHEMA
    if not with_index:  # an I24-1 database has no partial unique index either
        script = script.replace(
            "CREATE UNIQUE INDEX uq_loans_open_copy ON loans (copy_id) "
            "WHERE returned_on IS NULL;",
            "",
        )
    con.executescript(script)
    con.commit()
    con.close()


def columns(path: str) -> dict[str, tuple]:
    con = sqlite3.connect(path)
    rows = {r[1]: r for r in con.execute("PRAGMA table_info(loans)")}
    con.close()
    return rows


@pytest.mark.parametrize("with_index", [True, False])
def test_old_database_gets_renewal_columns_and_keeps_loans(
    tmp_path, with_index, password_hash
):
    path = str(tmp_path / "old.db")
    make_old_db(path, with_index)
    assert "renewed_count" not in columns(path)
    engine = make_engine(path)
    engine.dispose()
    cols = columns(path)
    assert cols["renewed_count"][3] == 1 and cols["renewed_count"][4] == "0"
    assert "renewed_on" in cols
    con = sqlite3.connect(path)
    assert con.execute(
        "SELECT id, renewed_count, renewed_on FROM loans ORDER BY id"
    ).fetchall() == [(1, 0, None), (2, 0, None), (3, 0, None)]
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master")}
    con.close()
    assert "uq_loans_open_copy" in names
    assert {"trg_loans_renewed_once_insert", "trg_loans_renewed_once_update"} <= names

    # Starting again changes nothing.
    engine = make_engine(path)
    engine.dispose()
    assert columns(path) == cols

    # The migrated database enforces one renewal and serves the new pages.
    factory = make_session_factory(make_engine(path))
    with factory() as s:
        loan = renew(s, "C001-1", TODAY)
        assert loan.due_on == date(2026, 6, 15)
        with pytest.raises(CirculationError, match="already renewed"):
            renew(s, "C001-1", TODAY)
        with pytest.raises(IntegrityError, match="renewed at most once"):
            s.execute(text("UPDATE loans SET renewed_count = 2 WHERE id = 1"))
        s.rollback()
    app = create_app(path, staff_password_hash=password_hash, today=lambda: TODAY)
    with TestClient(app) as c:
        sign_in(c)
        page = c.get("/overdue")
        assert page.status_code == 200 and "C001-2" in page.text
        assert "17" in page.text  # due 2026-05-15, 17 days before 2026-06-01


def test_migration_is_safe_when_started_twice_at_once(tmp_path):
    path = str(tmp_path / "old.db")
    make_old_db(path)
    errors: list[Exception] = []
    barrier = threading.Barrier(4)

    def worker() -> None:
        barrier.wait()
        try:
            make_engine(path).dispose()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert "renewed_count" in columns(path)


# ---- overdue list ----------------------------------------------------------


def test_overdue_list_order_and_contents(sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY - timedelta(days=15))  # 1 day overdue
        lend(s, "M0002", "C002-1", TODAY - timedelta(days=30))  # 16 days overdue
        lend(s, "M0003", "C003-1", TODAY - timedelta(days=20))  # 6 days overdue
        lend(s, "M0001", "C004-1", TODAY - timedelta(days=14))  # due today: not overdue
        lend(s, "M0002", "C005-1", TODAY - timedelta(days=40))
        return_copy(s, "C005-1", TODAY - timedelta(days=1))  # returned: not listed
        rows = overdue_loans(s, TODAY)
        assert [r.barcode for r in rows] == ["C002-1", "C003-1", "C001-1"]
        assert [r.days_overdue for r in rows] == [16, 6, 1]
        first = rows[0]
        assert (first.member_no, first.member_name, first.title) == (
            "M0002",
            "Member Two",
            "Book 2",
        )
        assert first.lent_on == TODAY - timedelta(days=30)
        assert first.due_on == TODAY - timedelta(days=16)
        assert count_overdue(s, TODAY) == 3
        assert overdue_loans(s, TODAY - timedelta(days=30)) == []


# ---- routes ----------------------------------------------------------------


def csrf_from(page: str) -> str:
    m = re.search(r'name="csrf_token" value="([^"]+)"', page)
    assert m, page
    return m.group(1)


def sign_in(c: TestClient) -> None:
    page = c.get("/staff/login")
    r = c.post(
        "/staff/login",
        data={"password": PASSWORD, "csrf_token": csrf_from(page.text)},
        follow_redirects=False,
    )
    assert r.status_code == 303


@pytest.fixture
def app_client(db_path, sessions, password_hash):
    app = create_app(db_path, staff_password_hash=password_hash, today=lambda: TODAY)
    with TestClient(app) as c:
        yield c


@pytest.fixture
def staff(app_client):
    sign_in(app_client)
    return app_client


def test_overdue_and_renew_need_sign_in(app_client, sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
    r = app_client.get("/overdue", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/staff/login?next=%2Foverdue"
    r = app_client.post(
        "/desk/renew", data={"barcode": "C001-1"}, follow_redirects=False
    )
    assert r.status_code == 303
    assert r.headers["location"].startswith("/staff/login")
    assert "Overdue" not in app_client.get("/").text.split("<main")[0]
    assert loan_of(sessions, "C001-1").renewed_count == 0


def test_renew_and_return_require_csrf(staff, sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
    for data in ({"barcode": "C001-1"}, {"barcode": "C001-1", "csrf_token": "forged"}):
        assert staff.post("/desk/renew", data=data).status_code == 403
        assert (
            staff.post("/desk/return", data={**data, "back": "/overdue"}).status_code
            == 403
        )
    loan = loan_of(sessions, "C001-1")
    assert loan.renewed_count == 0 and loan.returned_on is None


def test_renew_from_member_page_and_desk(staff, sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
        lend(s, "M0002", "C002-1", TODAY)
    page = staff.get("/members/M0001")
    assert "Renew<span" in page.text
    token = csrf_from(page.text)
    r = staff.post(
        "/desk/renew",
        data={
            "barcode": "C001-1",
            "csrf_token": token,
            "back": "/members/M0001",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"].startswith("/members/M0001?")
    page = staff.get(r.headers["location"])
    assert "Renewed C001-1 (Book 1) for M0001. New due date 2026-06-22." in page.text
    assert "Renew<span" not in page.text and "Renewed once" in page.text
    assert page.headers["cache-control"] == "no-store"

    desk = staff.get("/desk?member=M0002")
    assert "Renew<span" in desk.text
    r = staff.post(
        "/desk/renew",
        data={
            "barcode": "C002-1",
            "csrf_token": token,
            "back": "/desk?member=M0002",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"].startswith("/desk?")
    page = staff.get(r.headers["location"])
    assert "Renewed C002-1 (Book 2) for M0002. New due date 2026-06-22." in page.text
    assert "Member Two" in page.text  # the member lookup stays on the desk

    # Second renewal refused, shown on the member page.
    r = staff.post(
        "/desk/renew",
        data={"barcode": "C001-1", "csrf_token": token, "back": "/members/M0001"},
    )
    assert r.status_code == 200
    assert 'role="alert"' in r.text and "already renewed" in r.text
    assert "Member One" in r.text


def test_renew_refusal_on_desk_and_bad_back(staff, sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY - timedelta(days=17))
    token = csrf_from(staff.get("/desk").text)
    r = staff.post("/desk/renew", data={"barcode": "C001-1", "csrf_token": token})
    assert r.status_code == 200
    assert "3 days overdue" in r.text and 'role="alert"' in r.text
    r = staff.post(
        "/desk/renew",
        data={
            "barcode": "C001-1",
            "csrf_token": token,
            "back": "https://evil.example/",
        },
    )
    assert r.status_code == 200 and "Lending desk" in r.text
    r = staff.post(
        "/desk/renew",
        data={"barcode": "C404-1", "csrf_token": token, "back": "//evil.example"},
        follow_redirects=False,
    )
    assert r.status_code == 200 and "No copy has the barcode C404-1" in r.text


def test_overdue_page_lists_orders_and_returns(staff, sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY - timedelta(days=15))
        lend(s, "M0002", "C002-1", TODAY - timedelta(days=30))
        lend(s, "M0003", "C003-1", TODAY)
    r = staff.get("/overdue")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    body = r.text
    assert body.index("C002-1") < body.index("C001-1")
    assert "C003-1" not in body
    assert 'href="/members/M0002"' in body and "Member Two" in body
    assert "Book 2" in body and "2 overdue loans" in body
    assert '<span class="badge" aria-hidden="true">2</span>' in body
    token = csrf_from(body)
    r = staff.post(
        "/desk/return",
        data={"barcode": "C002-1", "csrf_token": token, "back": "/overdue"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"].startswith("/overdue?")
    page = staff.get(r.headers["location"])
    assert "Returned C002-1 (Book 2) from M0002." in page.text
    table = page.text.split("<tbody>")[1].split("</tbody>")[0]
    assert "C002-1" not in table and "C001-1" in table
    assert '<span class="badge" aria-hidden="true">1</span>' in page.text

    # Returning it again from the overdue page shows the refusal there.
    r = staff.post(
        "/desk/return",
        data={"barcode": "C002-1", "csrf_token": token, "back": "/overdue"},
    )
    assert r.status_code == 200
    assert "Overdue loans" in r.text and "is not on loan" in r.text


def test_overdue_page_empty_state(staff):
    r = staff.get("/overdue")
    assert r.status_code == 200
    assert "No loans are overdue." in r.text
    assert 'class="badge"' not in r.text


def test_return_from_member_page_goes_back_there(staff, sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
    token = csrf_from(staff.get("/members/M0001").text)
    r = staff.post(
        "/desk/return",
        data={"barcode": "C001-1", "csrf_token": token, "back": "/members/M0001"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"].startswith("/members/M0001?")
    page = staff.get(r.headers["location"])
    assert "Returned C001-1 (Book 1) from M0001." in page.text
    assert "No copies on loan." in page.text
