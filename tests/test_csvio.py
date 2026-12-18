from __future__ import annotations

import csv
import io
import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from perpustakaan import auth, csvio
from perpustakaan.app import create_app
from perpustakaan.circulation import lend, place_hold, return_copy
from perpustakaan.db import make_engine, make_session_factory
from perpustakaan.models import Copy, Member, Title

TODAY = date(2026, 6, 1)
PASSWORD = "csvio-test-password"


@pytest.fixture(scope="module")
def password_hash() -> str:
    return auth.hash_password(PASSWORD)


@pytest.fixture
def staff_client(tmp_path, password_hash):
    db = str(tmp_path / "lib.db")
    app = create_app(
        db,
        seed_demo=True,
        staff_password_hash=password_hash,
        today=lambda: TODAY,
    )
    with TestClient(app) as c:
        r = c.get("/staff/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', r.text).group(1)
        login = c.post(
            "/staff/login",
            data={"password": PASSWORD, "csrf_token": csrf, "next": "/data"},
            follow_redirects=False,
        )
        assert login.status_code == 303
        assert login.headers["location"] == "/data"
        yield c, db


def _get_csrf(client: TestClient, path: str = "/data") -> str:
    r = client.get(path)
    assert r.status_code == 200
    m = re.search(r'name="csrf_token" value="([^"]+)"', r.text)
    assert m is not None
    return m.group(1)


def _parse_csv(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def test_unauthenticated_redirects_to_login(tmp_path, password_hash):
    app = create_app(
        str(tmp_path / "lib.db"),
        seed_demo=True,
        staff_password_hash=password_hash,
        today=lambda: TODAY,
    )
    with TestClient(app) as c:
        for url in [
            "/data",
            "/data/export/catalogue.csv",
            "/data/export/members.csv",
            "/data/export/overdue.csv",
        ]:
            r = c.get(url, follow_redirects=False)
            assert r.status_code == 303
            assert r.headers["location"].startswith("/staff/login")
        for url in ["/data/import/catalogue", "/data/import/members"]:
            r = c.post(url, data={"csv_text": "x"}, follow_redirects=False)
            assert r.status_code == 303
            assert r.headers["location"].startswith("/staff/login")


def test_csrf_required_for_imports(staff_client):
    c, _ = staff_client
    for url in ["/data/import/catalogue", "/data/import/members"]:
        r = c.post(
            url,
            data={"csrf_token": "wrong", "csv_text": "member_no,name\nM9000,Test\n"},
        )
        assert r.status_code == 403
        r2 = c.post(
            url,
            data={"csrf_token": "wrong"},
            files={"file": ("test.csv", b"member_no,name\nM9000,Test\n", "text/csv")},
        )
        assert r2.status_code == 403


def test_export_catalogue_members_overdue_and_statuses(tmp_path, password_hash):
    db = str(tmp_path / "export.db")
    engine = make_engine(db)
    factory = make_session_factory(engine)
    with factory() as s:
        t1 = Title(
            title="Shelf Book", author="A. Writer", isbn="9780000000118", language="en"
        )
        t1.copies = [Copy(barcode="C101-1"), Copy(barcode="C101-2")]
        t2 = Title(title="Empty Book", author="B. Writer", isbn=None, language="ms")
        m1 = Member(member_no="M0001", name="Member One")
        m2 = Member(member_no="M0002", name="Member Two")
        m3 = Member(member_no="M0003", name="Member Three")
        s.add_all([t1, t2, m1, m2, m3])
        s.commit()
        # Lend C101-1 overdue (lent 20 days ago -> due 6 days ago)
        lend(s, "M0001", "C101-1", TODAY - timedelta(days=20))
        # Lend C101-2 and place a hold, then return so it becomes on_hold
        lend(s, "M0002", "C101-2", TODAY - timedelta(days=2))
        place_hold(s, "M0003", t1.id, TODAY - timedelta(days=1))
        return_copy(s, "C101-2", TODAY)
    engine.dispose()

    app = create_app(
        db, seed_demo=False, staff_password_hash=password_hash, today=lambda: TODAY
    )
    with TestClient(app) as c:
        r = c.get("/staff/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', r.text).group(1)
        c.post("/staff/login", data={"password": PASSWORD, "csrf_token": csrf})

        cat = c.get("/data/export/catalogue.csv")
        assert cat.status_code == 200
        assert cat.headers["content-type"].startswith("text/csv")
        assert "perpustakaan-catalogue.csv" in cat.headers["content-disposition"]
        assert cat.headers["cache-control"] == "no-store"
        cat_rows = _parse_csv(cat.text)
        by_barcode = {r["barcode"]: r for r in cat_rows}
        assert by_barcode["C101-1"]["status"] == "on_loan"
        assert by_barcode["C101-2"]["status"] == "on_hold"
        assert by_barcode[""]["title"] == "Empty Book"
        assert by_barcode[""]["status"] == ""

        mem = c.get("/data/export/members.csv")
        assert mem.status_code == 200
        mem_rows = {r["member_no"]: r for r in _parse_csv(mem.text)}
        assert mem_rows["M0001"]["on_loan"] == "1"
        assert mem_rows["M0001"]["overdue"] == "1"
        assert mem_rows["M0002"]["on_loan"] == "0"

        ov = c.get("/data/export/overdue.csv")
        assert ov.status_code == 200
        ov_rows = _parse_csv(ov.text)
        assert len(ov_rows) == 1
        assert ov_rows[0]["member_no"] == "M0001"
        assert ov_rows[0]["barcode"] == "C101-1"
        assert ov_rows[0]["days_overdue"] == "6"


def test_csv_formula_injection_escaped():
    assert csvio.safe_csv_cell("=SUM(A1:A2)") == "'=SUM(A1:A2)"
    assert csvio.safe_csv_cell("+cmd|' /C calc'!A0") == "'+cmd|' /C calc'!A0"
    assert csvio.safe_csv_cell("-2+3") == "'-2+3"
    assert csvio.safe_csv_cell("@SUM(1+1)") == "'@SUM(1+1)"
    assert csvio.safe_csv_cell("\t=1+1") == "'\t=1+1"
    assert csvio.safe_csv_cell("  =1+1") == "'  =1+1"
    assert csvio.safe_csv_cell("Normal Book") == "Normal Book"
    assert csvio.safe_csv_cell("") == ""


def test_import_catalogue_multipart_with_bom_and_idempotent_reimport(staff_client):
    c, db = staff_client
    csrf = _get_csrf(c)

    csv_body = (
        "\ufefftitle,author,isbn,language,barcode\r\n"
        "Cerita Pagi,A. Contoh,978-0-000000-99-6,ms,c099-1\r\n"
        "Cerita Pagi,A. Contoh,9780000000996,ms,c099-2\r\n"
        "Nota Ringkas,B. Contoh,,en,\r\n"
    ).encode("utf-8")

    r = c.post(
        "/data/import/catalogue",
        data={"csrf_token": csrf},
        files={"file": ("catalogue.csv", csv_body, "text/csv")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "done=import_catalogue" in r.headers["location"]
    assert "titles=2" in r.headers["location"]
    assert "copies=2" in r.headers["location"]
    assert "skipped=0" in r.headers["location"]

    page = c.get(r.headers["location"])
    assert page.status_code == 200
    assert "Imported 2 title(s) and 2 copy/copies (0 skipped)." in page.text

    # Re-export, add 1 copy to existing title, and re-import: existing copies skipped!
    exported = c.get("/data/export/catalogue.csv").text
    edited = exported + "Cerita Pagi,A. Contoh,9780000000996,ms,C099-3\r\n"
    csrf2 = _get_csrf(c)
    r2 = c.post(
        "/data/import/catalogue",
        data={"csrf_token": csrf2, "csv_text": edited},
        follow_redirects=False,
    )
    assert r2.status_code == 303
    assert "titles=0" in r2.headers["location"]
    assert "copies=1" in r2.headers["location"]

    engine = make_engine(db)
    with make_session_factory(engine)() as s:
        barcodes = set(s.scalars(select(Copy.barcode)))
        assert {"C099-1", "C099-2", "C099-3"}.issubset(barcodes)
    engine.dispose()


def test_import_catalogue_validation_is_atomic(staff_client):
    c, db = staff_client
    engine = make_engine(db)
    with make_session_factory(engine)() as s:
        before_titles = s.scalar(select(func.count(Title.id)))
        before_copies = s.scalar(select(func.count(Copy.id)))

    csrf = _get_csrf(c)
    bad_csv = (
        "title,author,isbn,language,barcode\n"
        "Valid Book,Good Author,9780000000880,en,C088-1\n"
        ",Missing Title,not-an-isbn,xx,C088-1\n"
        "Conflict Book,Other Author,,ms,C001-1\n"
    )
    r = c.post(
        "/data/import/catalogue",
        data={"csrf_token": csrf, "csv_text": bad_csv},
    )
    assert r.status_code == 400
    assert "nothing was imported" in r.text
    assert "Row 3:" in r.text
    assert "duplicate barcode" in r.text

    # Test barcode conflict against existing DB title
    conflict_csv = (
        "title,author,isbn,language,barcode\nDifferent Book,Other Author,,en,C001-1\n"
    )
    r2 = c.post(
        "/data/import/catalogue",
        data={"csrf_token": csrf, "csv_text": conflict_csv},
    )
    assert r2.status_code == 400
    assert "already belongs to" in r2.text

    with make_session_factory(engine)() as s:
        assert s.scalar(select(func.count(Title.id))) == before_titles
        assert s.scalar(select(func.count(Copy.id))) == before_copies
    engine.dispose()


def test_import_members_multipart_and_skip_existing(staff_client):
    c, db = staff_client
    csrf = _get_csrf(c)
    csv_body = (
        b"member_no,name,loan_limit\n"
        b"M0001,Duplicate Existing,5\n"
        b"m0099,Ahli Contoh Baru,\n"
        b"M0100,Sample Member Hundred,5\n"
    )

    r = c.post(
        "/data/import/members",
        data={"csrf_token": csrf},
        files={"file": ("members.csv", csv_body, "text/csv")},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert "done=import_members" in r.headers["location"]
    assert "members=2" in r.headers["location"]
    assert "skipped=1" in r.headers["location"]

    engine = make_engine(db)
    with make_session_factory(engine)() as s:
        m99 = s.scalar(select(Member).where(Member.member_no == "M0099"))
        m100 = s.scalar(select(Member).where(Member.member_no == "M0100"))
        assert m99 is not None and m99.loan_limit == 3
        assert m100 is not None and m100.loan_limit == 5
    engine.dispose()


def test_import_members_validation_atomic_and_bm_errors(staff_client):
    c, db = staff_client
    engine = make_engine(db)
    with make_session_factory(engine)() as s:
        before_members = s.scalar(select(func.count(Member.id)))

    # Switch to BM and verify /lang/ms?next=/data redirects to /data
    sw = c.get("/lang/ms?next=/data", follow_redirects=False)
    assert sw.status_code == 303
    assert sw.headers["location"] == "/data"

    data_bm = c.get("/data")
    assert data_bm.status_code == 200
    assert 'lang="ms"' in data_bm.text
    assert "Import dan eksport" in data_bm.text

    csrf = _get_csrf(c)
    bad_csv = (
        "member_no,name,loan_limit\n"
        "M0200,Valid Member,3\n"
        "BAD NO!, ,25\n"
        "M0200,Dup In File,2\n"
    )
    r = c.post(
        "/data/import/members",
        data={"csrf_token": csrf, "csv_text": bad_csv},
    )
    assert r.status_code == 400
    assert "tiada data diimport" in r.text
    assert "Baris 3:" in r.text
    assert "Baris 4:" in r.text

    with make_session_factory(engine)() as s:
        assert s.scalar(select(func.count(Member.id))) == before_members
    engine.dispose()


def test_import_edge_cases_empty_bad_utf8_missing_cols_oversized(staff_client):
    c, _ = staff_client
    csrf = _get_csrf(c)

    # Empty submission
    r_empty = c.post(
        "/data/import/members", data={"csrf_token": csrf, "csv_text": "  "}
    )
    assert r_empty.status_code == 400
    assert "Provide a CSV file or paste CSV rows." in r_empty.text

    # Invalid UTF-8 bytes
    r_utf8 = c.post(
        "/data/import/catalogue",
        data={"csrf_token": csrf},
        files={"file": ("bad.csv", b"\xff\xfe\x00", "text/csv")},
    )
    assert r_utf8.status_code == 400
    assert "UTF-8" in r_utf8.text

    # Missing required column
    r_cols = c.post(
        "/data/import/catalogue",
        data={"csrf_token": csrf, "csv_text": "title,author\nA,B\n"},
    )
    assert r_cols.status_code == 400
    assert "language" in r_cols.text

    # Header only (no data rows)
    r_norows = c.post(
        "/data/import/members",
        data={"csrf_token": csrf, "csv_text": "member_no,name\n\n"},
    )
    assert r_norows.status_code == 400
    assert "no data rows" in r_norows.text

    # Oversized body -> 413
    huge = b"a" * (csvio.MAX_CSV_BYTES + 32 * 1024)
    r_big = c.post(
        "/data/import/members",
        data={"csrf_token": csrf},
        files={"file": ("big.csv", huge, "text/csv")},
    )
    assert r_big.status_code == 413
    assert "512 KB" in r_big.text
