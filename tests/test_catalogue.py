from __future__ import annotations

import html
import re
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from perpustakaan import seed
from perpustakaan.catalogue import list_titles, search_pattern
from perpustakaan.db import make_engine, make_session_factory
from perpustakaan.models import Copy, Loan, Member, Title


def text_of(r) -> str:
    """Visible text with whitespace collapsed and entities decoded."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", r.text)).split())


def test_healthz(client: TestClient) -> None:
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.text == "ok\n"


def test_security_headers(client: TestClient) -> None:
    r = client.get("/")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"


def test_catalogue_lists_seeded_titles(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    page = r.text
    text = text_of(r)
    assert "10 titles, 15 of 20 copies on the shelf" in text
    for title, *_ in seed.TITLES:
        assert title in text_of(r)
    # Di Bawah Langit Senja has 3 copies, 1 on loan.
    assert "2 of 3" in page
    # The Lighthouse Keeper's Cat has 2 copies: one overdue loan, one returned loan.
    assert "1 of 2" in page
    assert "Demo data is made up" in page


def test_empty_catalogue(empty_client: TestClient) -> None:
    r = empty_client.get("/")
    assert r.status_code == 200
    assert "The catalogue is empty." in r.text
    assert "0 titles, 0 of 0 copies" in text_of(r)


def test_search_by_title_author_isbn_case_insensitive(client: TestClient) -> None:
    assert "Kisah Sang Kancil" in client.get("/", params={"q": "KANCIL"}).text
    r = client.get("/", params={"q": "example"})
    assert (
        "The Lighthouse Keeper" in r.text
        and "Results for “example”: 1 title" in text_of(r)
    )
    r = client.get("/", params={"q": "9780000000040"})
    assert "小镇的雨季" in r.text and "Robot" not in r.text


def test_search_treats_wildcards_literally(client: TestClient) -> None:
    r = client.get("/", params={"q": "%"})
    assert "No titles match" in r.text
    r = client.get("/", params={"q": "_"})
    assert "No titles match" in r.text


def test_search_no_match_and_long_query(client: TestClient) -> None:
    r = client.get("/", params={"q": "  nothing   here "})
    assert "No titles match “nothing here”." in r.text
    assert client.get("/", params={"q": "x" * 101}).status_code == 422


def test_search_escapes_html(client: TestClient) -> None:
    r = client.get("/", params={"q": "<script>alert(1)</script>"})
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;" in r.text


def test_search_pattern() -> None:
    assert search_pattern("a%b_c\\d") == "%a\\%b\\_c\\\\d%"


def test_counts_copies_without_loans_and_titles_without_copies() -> None:
    engine = make_engine(":memory:")
    sessions = make_session_factory(engine)
    with sessions() as s:
        s.add(Title(title="No copies", author="A", language="en"))
        t = Title(title="Two copies", author="B", language="ms")
        t.copies = [Copy(barcode="X1"), Copy(barcode="X2")]
        s.add(t)
        m = Member(member_no="M1", name="Ahli")
        s.add(m)
        s.commit()
        rows = {r.title: r for r in list_titles(s)}
        assert (rows["No copies"].copies, rows["No copies"].available) == (0, 0)
        assert (rows["Two copies"].copies, rows["Two copies"].available) == (2, 2)
        # Returned loans do not count as on loan.
        s.add(
            Loan(
                copy=t.copies[0],
                member=m,
                lent_on=date(2026, 1, 1),
                due_on=date(2026, 1, 15),
                returned_on=date(2026, 1, 3),
            )
        )
    engine.dispose()


def test_seed_only_fills_an_empty_database() -> None:
    engine = make_engine(":memory:")
    sessions = make_session_factory(engine)
    with sessions() as s:
        assert seed.load(s, date(2026, 12, 18)) is True
        assert seed.load(s, date(2026, 12, 18)) is False
        assert len(s.scalars(select(Title)).all()) == len(seed.TITLES)
        open_loans = s.scalars(select(Loan).where(Loan.returned_on.is_(None))).all()
        assert len(open_loans) == 5
    engine.dispose()


def test_seed_isbns_are_obviously_made_up() -> None:
    for _, _, isbn, _, _ in seed.TITLES:
        assert isbn is None or isbn.startswith("9780000000")


def test_static_css(client: TestClient) -> None:
    r = client.get("/static/app.css")
    assert r.status_code == 200 and "--brand" in r.text


def test_database_refuses_bad_rows() -> None:
    engine = make_engine(":memory:")
    sessions = make_session_factory(engine)
    with sessions() as s:
        s.add(Title(title="Bad language", author="A", language="fr"))
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()
        s.add(Member(member_no="M9", name="Ahli", loan_limit=0))
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()
        t = Title(title="Dates", author="A", language="en")
        t.copies = [Copy(barcode="D1")]
        m = Member(member_no="M1", name="Ahli")
        s.add_all([t, m])
        s.commit()
        s.add(
            Loan(
                copy=t.copies[0],
                member=m,
                lent_on=date(2026, 2, 1),
                due_on=date(2026, 1, 1),
            )
        )
        with pytest.raises(IntegrityError):
            s.commit()
    engine.dispose()
