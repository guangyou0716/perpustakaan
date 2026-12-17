"""Made-up demo library. Every title, author, member and ISBN here is invented."""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from perpustakaan.models import Copy, Loan, Member, Title

# (title, author, isbn or None, language, copies)
TITLES: list[tuple[str, str, str | None, str, int]] = [
    ("Di Bawah Langit Senja", "A. Rekaan", "9780000000019", "ms", 3),
    ("Kisah Sang Kancil dan Kawan-kawan", "Cerita Contoh", None, "ms", 2),
    ("The Lighthouse Keeper's Cat", "J. Example", "9780000000026", "en", 2),
    ("A Map of Quiet Islands", "Sam Placeholder", "9780000000033", "en", 1),
    ("小镇的雨季", "林示例", "9780000000040", "zh", 2),
    ("星星邮差", "陈样本", None, "zh", 1),
    ("Cerita Hari Hujan di Kampung", "Penulis Contoh", None, "ms", 1),
    ("Sains Mudah: Gunung Berapi", "Pasukan Demo", "9780000000057", "ms", 4),
    ("The Robot Who Liked Soup", "Pat Sample", "9780000000064", "en", 2),
    ("Resipi Kampung Datuk", "Dapur Contoh", None, "ms", 2),
]

MEMBERS: list[tuple[str, str]] = [
    ("M0001", "Ahli Contoh Satu"),
    ("M0002", "Ahli Contoh Dua"),
    ("M0003", "Sample Member Three"),
    ("M0004", "Ahli Contoh Empat"),
]


def load(session: Session, today: date) -> bool:
    """Fill an empty database with the demo library. Returns False if it already has titles."""
    if session.scalar(select(func.count(Title.id))):
        return False
    copies: list[Copy] = []
    for n, (title, author, isbn, lang, count) in enumerate(TITLES, start=1):
        t = Title(title=title, author=author, isbn=isbn, language=lang)
        t.copies = [Copy(barcode=f"C{n:03d}-{i}") for i in range(1, count + 1)]
        copies.extend(t.copies)
        session.add(t)
    members = [Member(member_no=no, name=name) for no, name in MEMBERS]
    session.add_all(members)
    session.flush()
    # A few loans: some on time, one overdue, one already returned.
    loans = [
        (copies[0], members[0], -3, None),
        (copies[3], members[1], -5, None),
        (copies[6], members[2], -20, None),  # overdue
        (copies[8], members[0], -10, None),
        (copies[1], members[3], -30, -16),  # returned
        (copies[15], members[1], -1, None),
    ]
    for copy, member, lent, returned in loans:
        lent_on = today + timedelta(days=lent)
        session.add(
            Loan(
                copy=copy,
                member=member,
                lent_on=lent_on,
                due_on=lent_on + timedelta(days=14),
                returned_on=None
                if returned is None
                else today + timedelta(days=returned),
            )
        )
    session.commit()
    return True
