from __future__ import annotations

import re
import threading
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from perpustakaan import auth
from perpustakaan.app import create_app
from perpustakaan.circulation import CirculationError, lend, list_members, return_copy
from perpustakaan.db import make_engine, make_session_factory
from perpustakaan.models import Copy, Loan, Member, Title

TODAY = date(2026, 6, 1)
PASSWORD = "desk-test-password"


@pytest.fixture(scope="module")
def password_hash() -> str:
    return auth.hash_password(PASSWORD)


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "library.db")


@pytest.fixture
def sessions(db_path):
    engine = make_engine(db_path)
    factory = make_session_factory(engine)
    with factory() as s:
        titles = []
        for n in range(1, 7):
            t = Title(title=f"Book {n}", author="A. Writer", isbn=None, language="en")
            t.copies = [Copy(barcode=f"C{n:03d}-1"), Copy(barcode=f"C{n:03d}-2")]
            titles.append(t)
        s.add_all(titles)
        s.add_all(
            [
                Member(member_no="M0001", name="Member One"),
                Member(member_no="M0002", name="Member Two"),
                Member(member_no="M0003", name="Member Three", loan_limit=1),
            ]
        )
        s.commit()
    yield factory
    engine.dispose()


def count_open(sessions) -> int:
    with sessions() as s:
        return len(list(s.scalars(select(Loan).where(Loan.returned_on.is_(None)))))


# ---- lending rules ---------------------------------------------------------


def test_lend_sets_due_date_14_days_later(sessions):
    with sessions() as s:
        loan = lend(s, "M0001", "C001-1", TODAY)
        assert loan.lent_on == TODAY
        assert loan.due_on == TODAY + timedelta(days=14)
        assert loan.returned_on is None


def test_lend_accepts_lower_case_and_spaces(sessions):
    with sessions() as s:
        loan = lend(s, " m0001 ", "c001-1", TODAY)
        assert loan.copy.barcode == "C001-1"


def test_copy_on_loan_cannot_be_lent_again(sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
    with (
        sessions() as s,
        pytest.raises(CirculationError, match="already on loan to M0001"),
    ):
        lend(s, "M0002", "C001-1", TODAY)
    assert count_open(sessions) == 1


def test_database_refuses_two_open_loans_for_one_copy(sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
        copy = s.scalar(select(Copy).where(Copy.barcode == "C001-1"))
        other = s.scalar(select(Member).where(Member.member_no == "M0002"))
        s.add(
            Loan(
                copy_id=copy.id,
                member_id=other.id,
                lent_on=TODAY,
                due_on=TODAY + timedelta(days=14),
            )
        )
        with pytest.raises(IntegrityError, match="UNIQUE"):
            s.commit()
        s.rollback()
        # A returned loan does not block a new one: the index only covers open loans.
        return_copy(s, "C001-1", TODAY)
        lend(s, "M0002", "C001-1", TODAY)
    assert count_open(sessions) == 1


def test_index_added_to_database_created_without_it(db_path, sessions):
    engine = make_engine(db_path)
    with engine.begin() as conn:
        conn.execute(text("DROP INDEX uq_loans_open_copy"))
    engine.dispose()
    engine = make_engine(db_path)
    with engine.connect() as conn:
        names = set(
            conn.scalars(text("SELECT name FROM sqlite_master WHERE type='index'"))
        )
    engine.dispose()
    assert "uq_loans_open_copy" in names


def test_loan_limit_default_3(sessions):
    with sessions() as s:
        for barcode in ("C001-1", "C002-1", "C003-1"):
            lend(s, "M0001", barcode, TODAY)
        with pytest.raises(CirculationError, match="already has 3 of 3"):
            lend(s, "M0001", "C004-1", TODAY)
    assert count_open(sessions) == 3
    with sessions() as s:
        return_copy(s, "C002-1", TODAY)
        lend(s, "M0001", "C004-1", TODAY)
    assert count_open(sessions) == 3


def test_member_specific_loan_limit(sessions):
    with sessions() as s:
        lend(s, "M0003", "C001-1", TODAY)
        with pytest.raises(CirculationError, match="already has 1 of 1"):
            lend(s, "M0003", "C002-1", TODAY)


def test_no_borrowing_while_overdue(sessions):
    lent_on = TODAY - timedelta(days=15)  # due yesterday
    with sessions() as s:
        lend(s, "M0001", "C001-1", lent_on)
        with pytest.raises(CirculationError, match="1 overdue loan"):
            lend(s, "M0001", "C002-1", TODAY)
    with sessions() as s:
        return_copy(s, "C001-1", TODAY)
        lend(s, "M0001", "C002-1", TODAY)


def test_due_today_is_not_overdue(sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY - timedelta(days=14))
        lend(s, "M0001", "C002-1", TODAY)


def test_unknown_member_or_copy(sessions):
    with sessions() as s:
        with pytest.raises(CirculationError, match="No member has the number M9999"):
            lend(s, "M9999", "C001-1", TODAY)
        with pytest.raises(CirculationError, match="No copy has the barcode C999-1"):
            lend(s, "M0001", "C999-1", TODAY)
        with pytest.raises(CirculationError, match="Enter both"):
            lend(s, "", "C001-1", TODAY)
    assert count_open(sessions) == 0


def test_return_closes_loan_and_frees_copy(sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
        loan = return_copy(s, "c001-1", TODAY + timedelta(days=3))
        assert loan.returned_on == TODAY + timedelta(days=3)
        with pytest.raises(CirculationError, match="is not on loan"):
            return_copy(s, "C001-1", TODAY)
        with pytest.raises(CirculationError, match="No copy has the barcode"):
            return_copy(s, "C404-1", TODAY)
        lend(s, "M0002", "C001-1", TODAY + timedelta(days=3))
    assert count_open(sessions) == 1


def test_member_list_counts(sessions):
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY - timedelta(days=20))
        lend(s, "M0002", "C002-1", TODAY)
        rows = {r.member_no: r for r in list_members(s, TODAY)}
    assert (rows["M0001"].on_loan, rows["M0001"].overdue) == (1, 1)
    assert not rows["M0001"].can_borrow
    assert (rows["M0002"].on_loan, rows["M0002"].overdue) == (1, 0)
    assert rows["M0002"].can_borrow
    assert rows["M0003"].on_loan == 0


def test_concurrent_lends_of_one_copy_only_one_succeeds(db_path, sessions):
    engine = make_engine(db_path)
    factory = make_session_factory(engine)
    results: list[str] = []
    barrier = threading.Barrier(6)

    def worker(member: str) -> None:
        with factory() as s:
            barrier.wait()
            try:
                lend(s, member, "C005-1", TODAY)
                results.append("ok")
            except CirculationError:
                results.append("refused")

    members = ["M0001", "M0002", "M0003", "M0001", "M0002", "M0003"]
    threads = [threading.Thread(target=worker, args=(m,)) for m in members]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    engine.dispose()
    assert results.count("ok") == 1
    with sessions() as s:
        copy = s.scalar(select(Copy).where(Copy.barcode == "C005-1"))
        open_for_copy = list(
            s.scalars(
                select(Loan).where(Loan.copy_id == copy.id, Loan.returned_on.is_(None))
            )
        )
    assert len(open_for_copy) == 1


# ---- staff sign-in, CSRF and pages ------------------------------------------


def csrf_from(page: str) -> str:
    m = re.search(r'name="csrf_token" value="([^"]+)"', page)
    assert m, page
    return m.group(1)


@pytest.fixture
def app_client(db_path, sessions, password_hash):
    app = create_app(db_path, staff_password_hash=password_hash, today=lambda: TODAY)
    with TestClient(app) as c:
        yield c


@pytest.fixture
def staff(app_client):
    page = app_client.get("/staff/login")
    r = app_client.post(
        "/staff/login",
        data={
            "password": PASSWORD,
            "csrf_token": csrf_from(page.text),
            "next": "/desk",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    return app_client


def test_password_hash_roundtrip():
    h = auth.hash_password("another password")
    assert h.startswith("scrypt$") and "another password" not in h
    assert auth.verify_password("another password", h)
    assert not auth.verify_password("another passwore", h)
    assert not auth.verify_password("x", "not-a-hash")
    assert not auth.verify_password("x", "scrypt$99999999999$8$1$aa$bb")
    assert auth.hash_password("same") != auth.hash_password("same")  # random salt


def test_session_cookie_tamper_and_expiry():
    s = auth.Sessions(b"k" * 32)
    cookie, sess = s.issue(now=1000)
    assert s.read(cookie, now=1001) == sess
    assert s.read(cookie[:-3] + "abc", now=1001) is None
    assert s.read(cookie, now=sess.expires) is None
    assert auth.Sessions(b"z" * 32).read(cookie, now=1001) is None


def test_bad_configured_hash_rejected(db_path):
    with pytest.raises(ValueError, match="hash-password"):
        create_app(db_path, staff_password_hash="plaintext-password")


def test_staff_pages_need_sign_in(app_client):
    for path in ("/desk", "/members", "/members/M0001"):
        r = app_client.get(path, follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"].startswith("/staff/login?next=")
    r = app_client.post(
        "/desk/lend",
        data={"member_no": "M0001", "barcode": "C001-1"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert app_client.get("/").status_code == 200  # catalogue stays public


def test_staff_pages_locked_without_password(db_path, sessions, monkeypatch):
    monkeypatch.delenv("PERPUSTAKAAN_STAFF_PASSWORD_HASH", raising=False)
    with TestClient(create_app(db_path)) as c:
        page = c.get("/staff/login")
        assert "Staff sign-in is not set up" in page.text
        r = c.post(
            "/staff/login",
            data={"password": "", "csrf_token": csrf_from(page.text)},
        )
        assert r.status_code in (401, 403)
        assert c.get("/desk", follow_redirects=False).status_code == 303


def test_wrong_password_and_cookie_flags(app_client):
    page = app_client.get("/staff/login")
    assert "httponly" in page.headers["set-cookie"].lower()
    r = app_client.post(
        "/staff/login", data={"password": "wrong", "csrf_token": csrf_from(page.text)}
    )
    assert r.status_code == 200
    assert "Wrong password." in r.text
    assert "perpustakaan_staff" not in app_client.cookies


def test_login_requires_csrf(app_client):
    app_client.get("/staff/login")
    r = app_client.post("/staff/login", data={"password": PASSWORD, "csrf_token": "x"})
    assert r.status_code == 403
    fresh = TestClient(app_client.app)
    r = fresh.post("/staff/login", data={"password": PASSWORD})
    assert r.status_code == 403


def test_login_cookie_flags_and_next_redirect(staff):
    staff.cookies.clear()
    page = staff.get("/staff/login")
    r = staff.post(
        "/staff/login",
        data={
            "password": PASSWORD,
            "csrf_token": csrf_from(page.text),
            "next": "https://evil.example/",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/desk"
    cookie = r.headers["set-cookie"].lower()
    assert "perpustakaan_staff=" in cookie
    assert "httponly" in cookie and "samesite=lax" in cookie
    r = staff.get("/members")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"


def test_login_next_to_members(app_client):
    r = app_client.get("/members", follow_redirects=False)
    assert r.headers["location"] == "/staff/login?next=%2Fmembers"


def test_members_pages(staff):
    with staff.app.state.sessions() as s:
        lend(s, "M0001", "C001-1", TODAY - timedelta(days=20))
    r = staff.get("/members")
    assert r.status_code == 200
    assert "M0001" in r.text and "no, overdue loan" in r.text
    r = staff.get("/members/m0002")
    assert r.status_code == 200 and "Member Two" in r.text
    assert "Can borrow 3 more." in r.text
    assert staff.get("/members/M9999").status_code == 404


def test_desk_lend_and_return_flow(staff):
    desk = staff.get("/desk")
    token = csrf_from(desk.text)
    r = staff.post(
        "/desk/lend",
        data={"member_no": "M0001", "barcode": "C001-1", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303
    page = staff.get(r.headers["location"])
    assert "Lent C001-1 (Book 1) to M0001. Due 2026-06-15." in page.text

    r = staff.post(
        "/desk/lend",
        data={"member_no": "M0002", "barcode": "C001-1", "csrf_token": token},
    )
    assert r.status_code == 200
    assert "already on loan to M0001" in r.text

    r = staff.post(
        "/desk/return",
        data={"barcode": "C001-1", "csrf_token": token},
        follow_redirects=False,
    )
    assert r.status_code == 303
    page = staff.get(r.headers["location"])
    assert "Returned C001-1 (Book 1) from M0001." in page.text


def test_desk_post_requires_csrf(staff, sessions):
    for path in ("/desk/lend", "/desk/return"):
        r = staff.post(path, data={"member_no": "M0001", "barcode": "C001-1"})
        assert r.status_code == 403
        r = staff.post(
            path,
            data={"member_no": "M0001", "barcode": "C001-1", "csrf_token": "forged"},
        )
        assert r.status_code == 403
    assert count_open(sessions) == 0


def test_logout_requires_csrf_and_ends_session(staff):
    token = csrf_from(staff.get("/desk").text)
    assert staff.post("/staff/logout", data={}).status_code == 403
    r = staff.post("/staff/logout", data={"csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303
    assert staff.get("/desk", follow_redirects=False).status_code == 303


def test_desk_lookups(staff):
    token = csrf_from(staff.get("/desk").text)
    staff.post(
        "/desk/lend",
        data={"member_no": "M0001", "barcode": "C001-1", "csrf_token": token},
    )
    page = staff.get("/desk?member=M0001").text
    assert "1 of 3 allowed loans out" in page and "C001-1" in page
    assert "on loan to" in staff.get("/desk?copy=C001-1").text
    assert "on the shelf" in staff.get("/desk?copy=C002-1").text
    assert "No member has the number M9999" in staff.get("/desk?member=M9999").text
