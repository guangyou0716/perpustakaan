"""Tests for EN / BM (Bahasa Melayu) UI localisation and language switching."""

from __future__ import annotations

import re
import string
from datetime import date

import pytest
from fastapi.testclient import TestClient

from perpustakaan import auth, i18n
from perpustakaan.app import create_app

DAY = date(2026, 12, 18)


def _placeholders(template: str) -> set[str]:
    return {
        field
        for _, field, _, _ in string.Formatter().parse(template)
        if field is not None
    }


def _make_staff_client(tmp_path) -> tuple[TestClient, str]:
    pw = "test-staff-pw-i18n"
    pw_hash = auth.hash_password(pw)
    app = create_app(
        str(tmp_path / "lib.db"),
        seed_demo=True,
        staff_password_hash=pw_hash,
        today=lambda: DAY,
    )
    client = TestClient(app)
    r = client.get("/staff/login")
    m = re.search(r'name="csrf_token" value="([^"]+)"', r.text)
    assert m is not None
    login_r = client.post(
        "/staff/login",
        data={"password": pw, "csrf_token": m.group(1), "next": "/desk"},
        follow_redirects=False,
    )
    assert login_r.status_code == 303
    desk_r = client.get("/desk")
    csrf_m = re.search(r'name="csrf_token" value="([^"]+)"', desk_r.text)
    assert csrf_m is not None
    return client, csrf_m.group(1)


def test_translation_keys_and_placeholders_match() -> None:
    en = i18n.STRINGS["en"]
    ms = i18n.STRINGS["ms"]
    assert set(en.keys()) == set(ms.keys())
    for key in en:
        assert _placeholders(en[key]) == _placeholders(ms[key]), (
            f"Placeholder mismatch for key {key!r}"
        )


def test_default_language_is_english(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert '<html lang="en">' in r.text
    assert "<h1>Catalogue</h1>" in r.text
    assert "Cookie" in r.headers.get("vary", "")


def test_switch_language_cookie_and_redirect(client: TestClient) -> None:
    r = client.get("/lang/ms?next=/", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    assert r.cookies.get(i18n.LANG_COOKIE) == "ms"
    set_cookie = r.headers.get("set-cookie", "").lower()
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie

    cat = client.get("/")
    assert cat.status_code == 200
    assert '<html lang="ms">' in cat.text
    assert "<h1>Katalog</h1>" in cat.text
    assert "kaunter pinjaman perpustakaan" in cat.text

    back = client.get("/lang/en?next=/", follow_redirects=False)
    assert back.status_code == 303
    assert back.cookies.get(i18n.LANG_COOKIE) == "en"
    assert '<html lang="en">' in client.get("/").text


def test_switch_language_strips_lang_query_and_preserves_search(
    client: TestClient,
) -> None:
    r = client.get("/lang/ms?next=/?q=sejarah%26lang=en", follow_redirects=False)
    assert r.status_code == 303
    # When properly urlencoded as ?q=sejarah&lang=en
    r2 = client.get(
        "/lang/ms", params={"next": "/?q=sejarah&lang=en"}, follow_redirects=False
    )
    assert r2.status_code == 303
    assert r2.headers["location"] == "/?q=sejarah"


@pytest.mark.parametrize(
    "bad_next",
    [
        "//evil.example/steal",
        "https://evil.example/",
        "/\\evil.example",
        "/unknown-path",
        "/desk\r\nX-Injected: 1",
    ],
)
def test_switch_language_rejects_unsafe_redirects(
    client: TestClient, bad_next: str
) -> None:
    r = client.get("/lang/ms", params={"next": bad_next}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/"


def test_switch_language_rejects_unknown_code(client: TestClient) -> None:
    r = client.get("/lang/fr?next=/", follow_redirects=False)
    assert r.status_code == 404


def test_query_param_overrides_cookie_without_mutating_it(client: TestClient) -> None:
    r_ms = client.get("/?lang=ms")
    assert '<html lang="ms">' in r_ms.text
    assert "<h1>Katalog</h1>" in r_ms.text
    # Next request without ?lang= still defaults to English
    assert '<html lang="en">' in client.get("/").text

    # Set cookie to ms, then override once with ?lang=en
    client.get("/lang/ms?next=/", follow_redirects=False)
    assert '<html lang="en">' in client.get("/?lang=en").text
    assert '<html lang="ms">' in client.get("/").text


def test_login_errors_in_bm(tmp_path) -> None:
    pw_hash = auth.hash_password("correct-pw")
    app = create_app(
        str(tmp_path / "lib.db"),
        seed_demo=True,
        staff_password_hash=pw_hash,
        today=lambda: DAY,
    )
    with TestClient(app) as client:
        client.get("/lang/ms?next=/staff/login", follow_redirects=False)
        page = client.get("/staff/login")
        assert '<html lang="ms">' in page.text
        assert "<h1>Log masuk staf</h1>" in page.text
        m = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
        assert m is not None
        bad = client.post(
            "/staff/login",
            data={"password": "wrong", "csrf_token": m.group(1), "next": "/desk"},
        )
        assert bad.status_code == 200
        assert "Kata laluan salah." in bad.text


def test_staff_pages_render_in_bm(tmp_path) -> None:
    client, _ = _make_staff_client(tmp_path)
    with client:
        client.get("/lang/ms?next=/desk", follow_redirects=False)

        desk = client.get("/desk")
        assert '<html lang="ms">' in desk.text
        assert "<h1>Kaunter pinjaman</h1>" in desk.text
        assert "Pinjamkan salinan" in desk.text
        assert "Pulangkan salinan" in desk.text

        members = client.get("/members")
        assert "<h1>Ahli</h1>" in members.text
        assert "Boleh pinjam" in members.text

        member = client.get("/members/M0001")
        assert member.status_code == 200
        assert "← Semua ahli" in member.text
        assert "<h2>Tempahan</h2>" in member.text
        # Verify title block does not contain leaked HTML
        title_m = re.search(r"<title>(.*?)</title>", member.text, re.DOTALL)
        assert title_m is not None
        assert "<h2" not in title_m.group(1)
        assert title_m.group(1).strip() == "M0001 · Ahli · perpustakaan"

        missing = client.get("/members/M9999")
        assert missing.status_code == 404
        assert "<h1>Ahli tidak ditemui</h1>" in missing.text
        assert "Tiada ahli dengan nombor M9999." in missing.text

        overdue = client.get("/overdue")
        assert "<h1>Pinjaman tertunggak</h1>" in overdue.text

        holds = client.get("/holds")
        assert "<h1>Tempahan</h1>" in holds.text
        assert "Sedia diambil" in holds.text
        assert "Senarai menunggu" in holds.text

        # CSRF failure renders in BM
        bad_csrf = client.post(
            "/desk/lend",
            data={"member_no": "M0001", "barcode": "C001-1", "csrf_token": "bad"},
        )
        assert bad_csrf.status_code == 403
        assert "<h1>Borang tamat tempoh</h1>" in bad_csrf.text


def test_circulation_errors_and_done_banners_in_bm(tmp_path) -> None:
    client, csrf = _make_staff_client(tmp_path)
    with client:
        client.get("/lang/ms?next=/desk", follow_redirects=False)

        # Lend error: unknown member
        err_r = client.post(
            "/desk/lend",
            data={"member_no": "M9999", "barcode": "C004-1", "csrf_token": csrf},
        )
        assert err_r.status_code == 200
        assert "Tiada ahli dengan nombor M9999." in err_r.text

        # Successful lend -> BM done banner
        lend_r = client.post(
            "/desk/lend",
            data={"member_no": "M0001", "barcode": "C004-1", "csrf_token": csrf},
            follow_redirects=True,
        )
        assert lend_r.status_code == 200
        assert "Dipinjamkan C004-1" in lend_r.text
        assert "Tarikh pulang 2027-01-01." in lend_r.text

        # Renew -> BM done banner
        renew_r = client.post(
            "/desk/renew",
            data={
                "barcode": "C004-1",
                "csrf_token": csrf,
                "back": "/desk?member=M0001",
            },
            follow_redirects=True,
        )
        assert renew_r.status_code == 200
        assert "Diperbaharui C004-1" in renew_r.text

        # Place hold error: missing title
        bad_hold = client.post(
            "/holds/place",
            data={"member_no": "M0002", "title_id": "", "csrf_token": csrf},
        )
        assert bad_hold.status_code == 200
        assert "Pilih tajuk untuk ditempah." in bad_hold.text

        # Return -> BM done banner
        ret_r = client.post(
            "/desk/return",
            data={"barcode": "C004-1", "csrf_token": csrf},
            follow_redirects=True,
        )
        assert ret_r.status_code == 200
        assert "Dipulangkan C004-1" in ret_r.text

        # Return again -> BM error
        ret_err = client.post(
            "/desk/return",
            data={"barcode": "C004-1", "csrf_token": csrf},
        )
        assert ret_err.status_code == 200
        assert "Salinan C004-1 tidak sedang dipinjam." in ret_err.text


def test_member_title_clean_in_english(tmp_path) -> None:
    client, _ = _make_staff_client(tmp_path)
    with client:
        r = client.get("/members/M0001")
        assert r.status_code == 200
        title_m = re.search(r"<title>(.*?)</title>", r.text, re.DOTALL)
        assert title_m is not None
        assert title_m.group(1).strip() == "M0001 · Members · perpustakaan"
        assert "<h2>Holds</h2>" in r.text
