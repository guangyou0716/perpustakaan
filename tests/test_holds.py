from __future__ import annotations

import re
import sqlite3
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from perpustakaan import auth
from perpustakaan.app import create_app
from perpustakaan.catalogue import list_titles
from perpustakaan.circulation import (
    HOLD_READY_DAYS,
    CirculationError,
    active_holds_for_member,
    cancel_hold,
    count_active_holds,
    expire_ready_holds,
    lend,
    list_active_holds,
    place_hold,
    ready_hold_for_copy,
    renew,
    return_copy,
    title_has_waiting_holds,
)
from perpustakaan.db import make_engine, make_session_factory
from perpustakaan.models import Copy, Hold, Member, Title

TODAY = date(2026, 6, 1)
PASSWORD = "holds-test-password"


@pytest.fixture(scope="module")
def password_hash() -> str:
    return auth.hash_password(PASSWORD)


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "library.db")


def fill(factory) -> dict[str, int]:
    with factory() as s:
        t1 = Title(title="Solo Copy Book", author="A. Writer", isbn=None, language="en")
        t1.copies = [Copy(barcode="C001-1")]
        t2 = Title(title="Two Copy Book", author="B. Writer", isbn=None, language="ms")
        t2.copies = [Copy(barcode="C002-1"), Copy(barcode="C002-2")]
        t3 = Title(title="Empty Book", author="C. Writer", isbn=None, language="en")
        s.add_all([t1, t2, t3])
        s.add_all(
            [
                Member(member_no="M0001", name="Member One"),
                Member(member_no="M0002", name="Member Two"),
                Member(member_no="M0003", name="Member Three"),
                Member(member_no="M0004", name="Member Four"),
            ]
        )
        s.commit()
        return {"solo": t1.id, "two": t2.id, "empty": t3.id}


@pytest.fixture
def env(db_path):
    engine = make_engine(db_path)
    factory = make_session_factory(engine)
    ids = fill(factory)
    yield factory, ids
    engine.dispose()


# ---- place hold rules ------------------------------------------------------


def test_place_hold_refused_when_copy_on_shelf(env) -> None:
    sessions, ids = env
    with sessions() as s, pytest.raises(CirculationError, match="C001-1.*on the shelf"):
        place_hold(s, "M0002", ids["solo"], TODAY)


def test_place_hold_refused_for_no_copies_unknown_member_or_title(env) -> None:
    sessions, ids = env
    with sessions() as s:
        with pytest.raises(CirculationError, match="no copies"):
            place_hold(s, "M0001", ids["empty"], TODAY)
        with pytest.raises(CirculationError, match="No member"):
            place_hold(s, "M9999", ids["solo"], TODAY)
        with pytest.raises(CirculationError, match="title was not found"):
            place_hold(s, "M0001", 99999, TODAY)
        with pytest.raises(CirculationError, match="Enter a member number"):
            place_hold(s, "   ", ids["solo"], TODAY)


def test_place_hold_refused_when_member_already_borrowed_or_holds_title(env) -> None:
    sessions, ids = env
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
        with pytest.raises(CirculationError, match="already has a copy"):
            place_hold(s, "M0001", ids["solo"], TODAY)
        hold = place_hold(s, "M0002", ids["solo"], TODAY)
        assert hold.status == "waiting"
        with pytest.raises(CirculationError, match="already has a hold"):
            place_hold(s, "M0002", ids["solo"], TODAY)


# ---- FIFO promotion, pickup, expiry, and renewal blocking -----------------


def test_return_promotes_oldest_waiting_hold_and_blocks_other_borrowers(env) -> None:
    sessions, ids = env
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
        h1 = place_hold(s, "M0002", ids["solo"], TODAY)
        h2 = place_hold(s, "M0003", ids["solo"], TODAY + timedelta(days=1))
        assert title_has_waiting_holds(s, ids["solo"])

        # Renewal is refused while someone is waiting.
        with pytest.raises(CirculationError, match="Someone is waiting"):
            renew(s, "C001-1", TODAY + timedelta(days=2))

        # Return promotes M0002 (FIFO) for 3 days; M0003 remains waiting at #1.
        ret_day = TODAY + timedelta(days=3)
        return_copy(s, "C001-1", ret_day)

        ready, waiting = list_active_holds(s, ret_day)
        assert len(ready) == 1
        assert ready[0].hold_id == h1.id
        assert ready[0].member_no == "M0002"
        assert ready[0].barcode == "C001-1"
        assert ready[0].expires_on == ret_day + timedelta(days=HOLD_READY_DAYS)

        assert len(waiting) == 1
        assert waiting[0].hold_id == h2.id
        assert waiting[0].position == 1

        # Catalogue shows 0 on shelf, 1 on hold shelf, 1 waiting.
        rows = {r.id: r for r in list_titles(s, today=ret_day)}
        assert rows[ids["solo"]].available == 0
        assert rows[ids["solo"]].held_ready == 1
        assert rows[ids["solo"]].waiting_holds == 1

        # Someone else cannot borrow the held copy.
        with pytest.raises(CirculationError, match="on the hold shelf for M0002"):
            lend(s, "M0003", "C001-1", ret_day)

        # M0002 can pick it up on the expiry day itself (inclusive).
        pickup_day = ret_day + timedelta(days=HOLD_READY_DAYS)
        loan = lend(s, "M0002", "C001-1", pickup_day)
        assert loan.member.member_no == "M0002"
        refreshed = s.get(Hold, h1.id)
        assert refreshed is not None
        assert refreshed.status == "fulfilled"
        assert refreshed.closed_on == pickup_day
        assert ready_hold_for_copy(s, loan.copy_id) is None


def test_expired_ready_hold_advances_to_next_waiting_then_shelf(env) -> None:
    sessions, ids = env
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
        h1 = place_hold(s, "M0002", ids["solo"], TODAY)
        h2 = place_hold(s, "M0003", ids["solo"], TODAY)
        return_copy(s, "C001-1", TODAY)

        # Still valid on day +3.
        assert expire_ready_holds(s, TODAY + timedelta(days=3)) == 0
        # Day +4: M0002 expires, M0003 becomes ready until day +7.
        day4 = TODAY + timedelta(days=4)
        assert expire_ready_holds(s, day4) == 1
        assert s.get(Hold, h1.id).status == "expired"
        h2_after = s.get(Hold, h2.id)
        assert h2_after.status == "ready"
        assert h2_after.expires_on == day4 + timedelta(days=HOLD_READY_DAYS)

        # Day +8: M0003 expires, no one else waiting -> copy returns to shelf.
        day8 = day4 + timedelta(days=HOLD_READY_DAYS + 1)
        rows = {r.id: r for r in list_titles(s, today=day8)}
        assert rows[ids["solo"]].available == 1
        assert rows[ids["solo"]].held_ready == 0
        assert s.get(Hold, h2.id).status == "expired"
        assert count_active_holds(s, day8) == 0


def test_two_copy_title_ready_hold_does_not_block_other_copy_renewal(env) -> None:
    sessions, ids = env
    with sessions() as s:
        lend(s, "M0001", "C002-1", TODAY)
        lend(s, "M0002", "C002-2", TODAY)
        place_hold(s, "M0003", ids["two"], TODAY)
        # While M0003 is waiting, M0001 cannot renew.
        with pytest.raises(CirculationError, match="Someone is waiting"):
            renew(s, "C002-1", TODAY + timedelta(days=1))
        # M0002 returns C002-2 -> M0003 becomes ready; 0 waiting holds left.
        return_copy(s, "C002-2", TODAY + timedelta(days=1))
        assert not title_has_waiting_holds(s, ids["two"])
        # Now M0001 can renew C002-1.
        loan = renew(s, "C002-1", TODAY + timedelta(days=2))
        assert loan.renewed_count == 1


def test_cancel_ready_hold_promotes_next_waiting_hold(env) -> None:
    sessions, ids = env
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
        h1 = place_hold(s, "M0002", ids["solo"], TODAY)
        h2 = place_hold(s, "M0003", ids["solo"], TODAY)
        return_copy(s, "C001-1", TODAY)

        cancelled, promoted = cancel_hold(s, h1.id, TODAY)
        assert cancelled.status == "cancelled"
        assert promoted is not None
        assert promoted.id == h2.id
        assert promoted.status == "ready"
        assert promoted.copy.barcode == "C001-1"

        # Cancelling M0003 returns copy to shelf.
        cancelled2, promoted2 = cancel_hold(s, h2.id, TODAY)
        assert cancelled2.status == "cancelled"
        assert promoted2 is None
        rows = {r.id: r for r in list_titles(s, today=TODAY)}
        assert rows[ids["solo"]].available == 1

        # Re-cancelling fails.
        with pytest.raises(CirculationError, match="already cancelled"):
            cancel_hold(s, h2.id, TODAY)


# ---- DB constraints & schema migration ------------------------------------


def test_db_partial_unique_indexes_and_rehold_after_close(env) -> None:
    sessions, ids = env
    with sessions() as s:
        lend(s, "M0001", "C001-1", TODAY)
        h1 = place_hold(s, "M0002", ids["solo"], TODAY)
        m2_id = h1.member_id
        # Raw insert of second active hold for same member + title violates unique index.
        with pytest.raises(IntegrityError):
            s.execute(
                text(
                    "INSERT INTO holds (title_id, member_id, placed_on, status) "
                    "VALUES (:t, :m, '2026-06-01', 'waiting')"
                ),
                {"t": ids["solo"], "m": m2_id},
            )
        s.rollback()

        # After cancelling, M0002 can place a fresh hold on the same title.
        cancel_hold(s, h1.id, TODAY)
        h2 = place_hold(s, "M0002", ids["solo"], TODAY)
        assert h2.status == "waiting"


def test_migrates_pre_i24_4_database(tmp_path) -> None:
    path = str(tmp_path / "old-i24-3.db")
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE titles (id INTEGER PRIMARY KEY, title VARCHAR(200), author VARCHAR(200), isbn VARCHAR(13), language VARCHAR(2));
        CREATE TABLE copies (id INTEGER PRIMARY KEY, title_id INTEGER, barcode VARCHAR(20));
        CREATE TABLE members (id INTEGER PRIMARY KEY, member_no VARCHAR(10), name VARCHAR(100), loan_limit INTEGER DEFAULT 3);
        CREATE TABLE loans (id INTEGER PRIMARY KEY, copy_id INTEGER, member_id INTEGER, lent_on DATE, due_on DATE, returned_on DATE, renewed_count INTEGER NOT NULL DEFAULT 0, renewed_on DATE);
        INSERT INTO titles VALUES (1, 'Old Book', 'Author', NULL, 'en');
        INSERT INTO copies VALUES (1, 1, 'OLD-1');
        INSERT INTO members VALUES (1, 'M1', 'One', 3), (2, 'M2', 'Two', 3);
        INSERT INTO loans VALUES (1, 1, 1, '2026-06-01', '2026-06-15', NULL, 0, NULL);
        """
    )
    conn.commit()
    conn.close()

    engine = make_engine(path)
    factory = make_session_factory(engine)
    with factory() as s:
        h = place_hold(s, "M2", 1, TODAY)
        assert h.status == "waiting"
        indexes = {
            row[1] for row in s.execute(text("PRAGMA index_list(holds)")).fetchall()
        }
        assert "uq_holds_active_member_title" in indexes
        assert "uq_holds_ready_copy" in indexes
    engine.dispose()


# ---- HTTP routes, auth & CSRF ---------------------------------------------


def csrf_from(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, "csrf_token missing"
    return match.group(1)


def staff_client(db_path: str, password_hash: str, day: list[date]) -> TestClient:
    app = create_app(
        db_path=db_path,
        seed_demo=False,
        staff_password_hash=password_hash,
        today=lambda: day[0],
    )
    fill(app.state.sessions)
    client = TestClient(app)
    login_page = client.get("/staff/login")
    r = client.post(
        "/staff/login",
        data={"password": PASSWORD, "csrf_token": csrf_from(login_page.text)},
        follow_redirects=False,
    )
    assert r.status_code == 303
    return client


def test_holds_routes_require_staff_and_csrf(db_path, password_hash) -> None:
    app = create_app(
        db_path=db_path,
        seed_demo=False,
        staff_password_hash=password_hash,
        today=lambda: TODAY,
    )
    fill(app.state.sessions)
    anon = TestClient(app)
    r = anon.get("/holds", follow_redirects=False)
    assert r.status_code == 303
    assert "/staff/login?next=%2Fholds" in r.headers["location"]
    r2 = anon.post(
        "/holds/place",
        data={"member_no": "M0002", "title_id": "1"},
        follow_redirects=False,
    )
    assert r2.status_code == 303

    client = staff_client(db_path + ".2", password_hash, [TODAY])
    r3 = client.post(
        "/holds/place",
        data={"member_no": "M0002", "title_id": "1", "csrf_token": "bad"},
    )
    assert r3.status_code == 403
    r4 = client.post("/holds/1/cancel", data={"csrf_token": "bad"})
    assert r4.status_code == 403


def test_full_web_holds_workflow(db_path, password_hash) -> None:
    day = [TODAY]
    client = staff_client(db_path, password_hash, day)

    # Lend C001-1 to M0001.
    desk = client.get("/desk")
    token = csrf_from(desk.text)
    r = client.post(
        "/desk/lend",
        data={"csrf_token": token, "member_no": "M0001", "barcode": "C001-1"},
        follow_redirects=True,
    )
    assert r.status_code == 200
    assert "Lent C001-1" in r.text

    # Place holds for M0002 and M0003 via /holds/place.
    holds_page = client.get("/holds")
    assert holds_page.status_code == 200
    assert holds_page.headers.get("cache-control") == "no-store"
    with client.app.state.sessions() as s:
        solo_id = s.scalar(select(Title.id).where(Title.title == "Solo Copy Book"))
    assert solo_id is not None

    for member_no in ("M0002", "M0003"):
        r = client.post(
            "/holds/place",
            data={
                "csrf_token": token,
                "member_no": member_no,
                "title_id": str(solo_id),
            },
            follow_redirects=True,
        )
        assert r.status_code == 200
        assert f"Placed hold on Solo Copy Book for {member_no}" in r.text

    # Return C001-1 on /desk -> notice says Keep on hold shelf for M0002.
    r = client.post(
        "/desk/return",
        data={"csrf_token": token, "barcode": "C001-1"},
        follow_redirects=True,
    )
    assert "Keep on hold shelf for M0002" in r.text

    # Copy lookup on /desk shows hold shelf status.
    lookup = client.get("/desk", params={"copy": "C001-1"})
    assert "on the hold shelf for" in lookup.text
    assert "M0002" in lookup.text

    # Public catalogue shows hold counts without exposing member numbers.
    anon = TestClient(client.app)
    cat = anon.get("/")
    assert "1 on hold shelf" in cat.text
    assert "1 waiting" in cat.text
    assert "M0002" not in cat.text
    assert "M0003" not in cat.text

    # Member page shows M0002's ready hold and M0003's waiting hold (#1).
    m2_page = client.get("/members/M0002")
    assert "Solo Copy Book" in m2_page.text
    assert "pick up by" in m2_page.text
    m3_page = client.get("/members/M0003")
    assert "#1 in queue" in m3_page.text

    # Lend ready copy directly from /holds page.
    r = client.post(
        "/desk/lend",
        data={
            "csrf_token": token,
            "member_no": "M0002",
            "barcode": "C001-1",
            "back": "/holds",
        },
        follow_redirects=True,
    )
    assert r.url.path == "/holds"
    assert "Lent C001-1 (Solo Copy Book) to M0002" in r.text

    # Cancel M0003's waiting hold from M0003's member page.
    with client.app.state.sessions() as s:
        m3 = s.scalar(select(Member).where(Member.member_no == "M0003"))
        m3_holds = active_holds_for_member(s, m3.id, TODAY)
        assert len(m3_holds) == 1
        h3_id = m3_holds[0].hold_id
    r = client.post(
        f"/holds/{h3_id}/cancel",
        data={"csrf_token": token, "back": "/members/M0003"},
        follow_redirects=True,
    )
    assert r.url.path == "/members/M0003"
    assert "Cancelled hold on Solo Copy Book for M0003" in r.text
    assert "No active holds." in r.text
