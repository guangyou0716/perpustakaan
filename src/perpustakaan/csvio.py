"""CSV export and import for catalogue, members and overdue loans."""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import date
from email.message import Message

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from perpustakaan import circulation
from perpustakaan.models import Copy, Hold, Loan, Member, Title

MAX_CSV_BYTES = 512 * 1024  # 512 KiB
MAX_CSV_ROWS = 1000
VALID_LANGUAGES = frozenset({"ms", "en", "zh", "ta"})
MAX_TITLE = 200
MAX_AUTHOR = 200
MAX_ISBN = 13
MAX_NAME = 100
MIN_LOAN_LIMIT = 1
MAX_LOAN_LIMIT = 20
DEFAULT_LOAN_LIMIT = 3

_MEMBER_NO_RE = re.compile(r"^[A-Z0-9_-]{1,10}$")
_ISBN_RE = re.compile(r"^(?:[0-9]{13}|[0-9]{9}[0-9X])$")
_FORMULA_CHARS = ("=", "+", "-", "@", "\t", "\r")


def safe_csv_cell(value: object) -> str:
    """Neutralise spreadsheet formula prefixes (OWASP CSV injection defence)."""
    text = "" if value is None else str(value)
    if not text:
        return ""
    if text[0] in _FORMULA_CHARS or text.lstrip(" \t").startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _write_csv(headers: list[str], rows: list[list[object]]) -> str:
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow([safe_csv_cell(cell) for cell in row])
    return buf.getvalue()


@dataclass(frozen=True)
class DataCounts:
    titles: int
    copies: int
    members: int
    overdue: int


def data_counts(session: Session, today: date) -> DataCounts:
    titles = session.scalar(select(func.count(Title.id))) or 0
    copies = session.scalar(select(func.count(Copy.id))) or 0
    members = session.scalar(select(func.count(Member.id))) or 0
    overdue = circulation.count_overdue(session, today)
    return DataCounts(titles=titles, copies=copies, members=members, overdue=overdue)


def export_catalogue_csv(session: Session, today: date) -> str:
    """Export all titles and copies with live copy availability status."""
    circulation.expire_ready_holds(session, today)
    open_copy_ids = set(
        session.scalars(select(Loan.copy_id).where(Loan.returned_on.is_(None)))
    )
    ready_copy_ids = set(
        session.scalars(
            select(Hold.copy_id).where(
                Hold.status == "ready", Hold.copy_id.is_not(None)
            )
        )
    )
    titles = list(
        session.scalars(
            select(Title)
            .options(joinedload(Title.copies))
            .order_by(func.lower(Title.title), Title.id)
        ).unique()
    )
    rows: list[list[object]] = []
    for title in titles:
        if not title.copies:
            rows.append(
                [title.title, title.author, title.isbn or "", title.language, "", ""]
            )
            continue
        for copy in sorted(title.copies, key=lambda c: c.barcode):
            if copy.id in open_copy_ids:
                status = "on_loan"
            elif copy.id in ready_copy_ids:
                status = "on_hold"
            else:
                status = "available"
            rows.append(
                [
                    title.title,
                    title.author,
                    title.isbn or "",
                    title.language,
                    copy.barcode,
                    status,
                ]
            )
    return _write_csv(
        ["title", "author", "isbn", "language", "barcode", "status"], rows
    )


def export_members_csv(session: Session, today: date) -> str:
    """Export all members with their current open and overdue loan counts."""
    members = circulation.list_members(session, today)
    rows = [[m.member_no, m.name, m.loan_limit, m.on_loan, m.overdue] for m in members]
    return _write_csv(["member_no", "name", "loan_limit", "on_loan", "overdue"], rows)


def export_overdue_csv(session: Session, today: date) -> str:
    """Export currently overdue loans, most overdue first."""
    items = circulation.overdue_loans(session, today)
    rows = [
        [
            item.member_no,
            item.member_name,
            item.barcode,
            item.title,
            item.lent_on.isoformat(),
            item.due_on.isoformat(),
            item.days_overdue,
        ]
        for item in items
    ]
    return _write_csv(
        [
            "member_no",
            "member_name",
            "barcode",
            "title",
            "lent_on",
            "due_on",
            "days_overdue",
        ],
        rows,
    )


@dataclass(frozen=True)
class CsvRowError:
    row: int  # 0 for file/header error; >= 2 for data rows
    code: str
    params: dict[str, object]


class CsvImportError(Exception):
    """Validation error(s) for a CSV import. Nothing is committed when raised."""

    def __init__(self, errors: list[CsvRowError]) -> None:
        super().__init__(f"{len(errors)} CSV import error(s)")
        self.errors = errors


@dataclass(frozen=True)
class CatalogueImportResult:
    titles_added: int
    copies_added: int
    skipped: int


@dataclass(frozen=True)
class MembersImportResult:
    members_added: int
    skipped: int


def _decode_csv(raw: bytes | str) -> str:
    if isinstance(raw, bytes):
        if len(raw) > MAX_CSV_BYTES:
            raise CsvImportError(
                [CsvRowError(0, "csv.too_large", {"max_kb": MAX_CSV_BYTES // 1024})]
            )
        try:
            return raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise CsvImportError([CsvRowError(0, "csv.invalid_utf8", {})]) from exc
    if len(raw.encode("utf-8")) > MAX_CSV_BYTES:
        raise CsvImportError(
            [CsvRowError(0, "csv.too_large", {"max_kb": MAX_CSV_BYTES // 1024})]
        )
    return raw.lstrip("\ufeff")


def _parse_csv_rows(
    raw: bytes | str, required_headers: set[str]
) -> list[tuple[int, dict[str, str]]]:
    text = _decode_csv(raw)
    if not text.strip():
        raise CsvImportError([CsvRowError(0, "csv.empty", {})])
    try:
        reader = csv.reader(io.StringIO(text, newline=""))
        header_row = next(reader, None)
    except csv.Error as exc:
        raise CsvImportError([CsvRowError(0, "csv.malformed", {})]) from exc
    if not header_row:
        raise CsvImportError([CsvRowError(0, "csv.empty", {})])
    headers = [h.strip().lower() for h in header_row]
    missing = sorted(required_headers - set(headers))
    if missing:
        raise CsvImportError(
            [CsvRowError(0, "csv.missing_columns", {"cols": ", ".join(missing)})]
        )
    rows: list[tuple[int, dict[str, str]]] = []
    try:
        for row_num, cells in enumerate(reader, start=2):
            if all(not c.strip() for c in cells):
                continue
            if len(rows) >= MAX_CSV_ROWS:
                raise CsvImportError(
                    [CsvRowError(0, "csv.too_many_rows", {"max_rows": MAX_CSV_ROWS})]
                )
            record = {
                headers[i]: (cells[i].strip() if i < len(cells) else "")
                for i in range(len(headers))
                if headers[i]
            }
            rows.append((row_num, record))
    except csv.Error as exc:
        raise CsvImportError([CsvRowError(0, "csv.malformed", {})]) from exc
    if not rows:
        raise CsvImportError([CsvRowError(0, "csv.no_rows", {})])
    return rows


def _normalise_isbn(raw: str) -> str | None:
    cleaned = raw.replace("-", "").replace(" ", "").upper()
    if not cleaned:
        return None
    if len(cleaned) > MAX_ISBN or not _ISBN_RE.fullmatch(cleaned):
        return ""  # sentinel for invalid
    return cleaned


def _title_key(title: str, author: str, language: str) -> tuple[str, str, str]:
    return (title.casefold(), author.casefold(), language.casefold())


def import_catalogue_csv(session: Session, raw: bytes | str) -> CatalogueImportResult:
    """Validate and atomically import titles and copies from CSV."""
    parsed = _parse_csv_rows(raw, {"title", "author", "language"})
    errors: list[CsvRowError] = []
    seen_barcodes: dict[str, int] = {}
    cleaned_rows: list[tuple[int, str, str, str | None, str, str | None]] = []

    for row_num, rec in parsed:
        title = " ".join(rec.get("title", "").split())
        author = " ".join(rec.get("author", "").split())
        lang = rec.get("language", "").strip().lower()
        isbn_raw = rec.get("isbn", "").strip()
        barcode_raw = rec.get("barcode", "").strip()

        row_ok = True
        if not title:
            errors.append(CsvRowError(row_num, "csv.title_required", {}))
            row_ok = False
        elif len(title) > MAX_TITLE:
            errors.append(
                CsvRowError(row_num, "csv.title_too_long", {"max": MAX_TITLE})
            )
            row_ok = False

        if not author:
            errors.append(CsvRowError(row_num, "csv.author_required", {}))
            row_ok = False
        elif len(author) > MAX_AUTHOR:
            errors.append(
                CsvRowError(row_num, "csv.author_too_long", {"max": MAX_AUTHOR})
            )
            row_ok = False

        if lang not in VALID_LANGUAGES:
            errors.append(
                CsvRowError(row_num, "csv.invalid_language", {"value": lang or "-"})
            )
            row_ok = False

        isbn = _normalise_isbn(isbn_raw)
        if isbn == "":
            errors.append(CsvRowError(row_num, "csv.invalid_isbn", {"value": isbn_raw}))
            row_ok = False

        barcode: str | None = None
        if barcode_raw:
            barcode = " ".join(barcode_raw.split()).upper()
            if len(barcode) > circulation.MAX_BARCODE:
                errors.append(
                    CsvRowError(
                        row_num,
                        "csv.barcode_too_long",
                        {"max": circulation.MAX_BARCODE},
                    )
                )
                row_ok = False
            elif barcode in seen_barcodes:
                errors.append(
                    CsvRowError(
                        row_num,
                        "csv.duplicate_barcode",
                        {"barcode": barcode, "first_row": seen_barcodes[barcode]},
                    )
                )
                row_ok = False
            else:
                seen_barcodes[barcode] = row_num

        if row_ok:
            cleaned_rows.append((row_num, title, author, isbn, lang, barcode))

    if errors:
        raise CsvImportError(errors)

    # db.py's begin listener opens every transaction with BEGIN IMMEDIATE.
    try:
        existing_titles = list(session.scalars(select(Title)))
        by_isbn: dict[str, Title] = {
            t.isbn: t for t in existing_titles if t.isbn is not None
        }
        by_key: dict[tuple[str, str, str], Title] = {
            _title_key(t.title, t.author, t.language): t
            for t in existing_titles
            if t.isbn is None
        }
        existing_copies: dict[str, Copy] = {
            c.barcode: c
            for c in session.scalars(select(Copy).options(joinedload(Copy.title)))
        }

        # Check barcode conflicts against DB before mutating anything.
        conflict_errors: list[CsvRowError] = []
        for row_num, title, author, isbn, lang, barcode in cleaned_rows:
            if barcode is not None and barcode in existing_copies:
                existing_title = existing_copies[barcode].title
                same_isbn = isbn is not None and existing_title.isbn == isbn
                same_meta = _title_key(
                    existing_title.title, existing_title.author, existing_title.language
                ) == _title_key(title, author, lang)
                if not (same_isbn or same_meta):
                    conflict_errors.append(
                        CsvRowError(
                            row_num,
                            "csv.barcode_conflict",
                            {"barcode": barcode, "existing": existing_title.title},
                        )
                    )
        if conflict_errors:
            session.rollback()
            raise CsvImportError(conflict_errors)

        titles_added = 0
        copies_added = 0
        skipped = 0

        for _row_num, title, author, isbn, lang, barcode in cleaned_rows:
            target: Title | None = None
            if isbn is not None:
                target = by_isbn.get(isbn)
            else:
                target = by_key.get(_title_key(title, author, lang))

            if target is None:
                target = Title(title=title, author=author, isbn=isbn, language=lang)
                session.add(target)
                session.flush()
                if isbn is not None:
                    by_isbn[isbn] = target
                else:
                    by_key[_title_key(title, author, lang)] = target
                titles_added += 1
                if barcode is not None:
                    copy = Copy(title=target, barcode=barcode)
                    session.add(copy)
                    existing_copies[barcode] = copy
                    copies_added += 1
            else:
                if barcode is None or barcode in existing_copies:
                    skipped += 1
                else:
                    copy = Copy(title=target, barcode=barcode)
                    session.add(copy)
                    existing_copies[barcode] = copy
                    copies_added += 1

        session.commit()
    except CsvImportError:
        raise
    except Exception:
        session.rollback()
        raise

    return CatalogueImportResult(
        titles_added=titles_added, copies_added=copies_added, skipped=skipped
    )


def import_members_csv(session: Session, raw: bytes | str) -> MembersImportResult:
    """Validate and atomically import members from CSV. Existing member_nos are skipped."""
    parsed = _parse_csv_rows(raw, {"member_no", "name"})
    errors: list[CsvRowError] = []
    seen_members: dict[str, int] = {}
    cleaned_rows: list[tuple[str, str, int]] = []

    for row_num, rec in parsed:
        member_no = " ".join(rec.get("member_no", "").split()).upper()
        name = " ".join(rec.get("name", "").split())
        limit_raw = rec.get("loan_limit", "").strip()

        row_ok = True
        if not member_no:
            errors.append(CsvRowError(row_num, "csv.member_no_required", {}))
            row_ok = False
        elif not _MEMBER_NO_RE.fullmatch(member_no):
            errors.append(
                CsvRowError(row_num, "csv.invalid_member_no", {"value": member_no[:20]})
            )
            row_ok = False
        elif member_no in seen_members:
            errors.append(
                CsvRowError(
                    row_num,
                    "csv.duplicate_member_no",
                    {"member_no": member_no, "first_row": seen_members[member_no]},
                )
            )
            row_ok = False
        else:
            seen_members[member_no] = row_num

        if not name:
            errors.append(CsvRowError(row_num, "csv.name_required", {}))
            row_ok = False
        elif len(name) > MAX_NAME:
            errors.append(CsvRowError(row_num, "csv.name_too_long", {"max": MAX_NAME}))
            row_ok = False

        loan_limit = DEFAULT_LOAN_LIMIT
        if limit_raw:
            try:
                loan_limit = int(limit_raw)
            except ValueError:
                loan_limit = -1
            if not (MIN_LOAN_LIMIT <= loan_limit <= MAX_LOAN_LIMIT):
                errors.append(
                    CsvRowError(
                        row_num,
                        "csv.invalid_loan_limit",
                        {
                            "value": limit_raw[:20],
                            "min": MIN_LOAN_LIMIT,
                            "max": MAX_LOAN_LIMIT,
                        },
                    )
                )
                row_ok = False

        if row_ok:
            cleaned_rows.append((member_no, name, loan_limit))

    if errors:
        raise CsvImportError(errors)

    # db.py's begin listener opens every transaction with BEGIN IMMEDIATE.
    try:
        existing = set(session.scalars(select(Member.member_no)))
        members_added = 0
        skipped = 0
        for member_no, name, loan_limit in cleaned_rows:
            if member_no in existing:
                skipped += 1
            else:
                session.add(
                    Member(member_no=member_no, name=name, loan_limit=loan_limit)
                )
                existing.add(member_no)
                members_added += 1
        session.commit()
    except Exception:
        session.rollback()
        raise

    return MembersImportResult(members_added=members_added, skipped=skipped)


def parse_multipart_form(
    content_type: str, body: bytes
) -> tuple[dict[str, str], dict[str, bytes]]:
    """Parse multipart/form-data using the Python stdlib (no python-multipart required)."""
    msg = Message()
    msg["Content-Type"] = content_type
    boundary = msg.get_param("boundary")
    if not boundary or not isinstance(boundary, str):
        return {}, {}
    delim = b"--" + boundary.encode("latin-1", "ignore")
    parts = body.split(delim)
    fields: dict[str, str] = {}
    files: dict[str, bytes] = {}
    for part in parts[1:]:
        if part.startswith(b"--"):
            break
        if part.startswith(b"\r\n"):
            part = part[2:]
        elif part.startswith(b"\n"):
            part = part[1:]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        elif part.endswith(b"\n"):
            part = part[:-1]
        sep = b"\r\n\r\n"
        idx = part.find(sep)
        if idx == -1:
            sep = b"\n\n"
            idx = part.find(sep)
        if idx == -1:
            continue
        header_bytes = part[:idx]
        payload = part[idx + len(sep) :]
        disp = Message()
        for line in header_bytes.decode("latin-1", "replace").splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                if k.strip().lower() == "content-disposition":
                    disp["Content-Disposition"] = v.strip()
        name = disp.get_param("name", header="Content-Disposition")
        if not name or not isinstance(name, str):
            continue
        filename = disp.get_param("filename", header="Content-Disposition")
        if filename is not None:
            files[name] = payload
        else:
            fields[name] = payload.decode("utf-8", "replace")
    return fields, files
