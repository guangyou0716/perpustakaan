# perpustakaan

A lending desk for small community libraries, school resource centres (*pusat sumber sekolah*) and reading
corners. It shows the **catalogue** (every title with how many of its copies are on the shelf, and a search by
title, author or ISBN). After staff sign-in it also has a **lending desk** for lending and returning copies and
a **members** list showing who can borrow, renewals, an **overdue** list and a **holds** queue.

> Status: MVP core circulation complete. Working now: catalogue with availability and search, staff sign-in,
> members, lending and returns with the lending rules below, renewals, an overdue list, a FIFO holds queue, an English / Bahasa Melayu (EN/BM) UI and staff CSV import/export.
> There is no hosted demo (it is a server app with a SQLite database); run it locally as below.

## Screenshots

| Catalogue (desktop) | Catalogue (phone, 390 px) |
|---|---|
| ![Catalogue page on desktop: ten made-up titles with author, language and how many copies are on the shelf](docs/catalogue-desktop.png) | ![Catalogue page on a phone: each title shown as a card with author, language and availability](docs/catalogue-mobile.png) |

| Lending desk (desktop) | Lending desk (phone, 390 px) |
|---|---|
| ![Lending desk on desktop: forms to lend a copy, return a copy, look up a copy and show a member's loans](docs/desk-desktop.png) | ![Lending desk on a phone: the lend, return and member sections stacked](docs/desk-mobile.png) |

| Members (desktop) | Members (phone, 390 px) |
|---|---|
| ![Members list on desktop: each made-up member with loans out of their limit, overdue loans and whether they can borrow](docs/members-desktop.png) | ![Members list on a phone: each member as a card with labelled loan counts](docs/members-mobile.png) |

| Overdue loans (desktop) | Overdue loans (phone, 390 px) |
|---|---|
| ![Overdue loans page on desktop: navigation with an overdue count, and a table of overdue loans with member, title, copy, lent and due dates, days overdue and a Return button](docs/overdue-desktop.png) | ![Overdue loans page on a phone: the overdue loan shown as a card with labelled dates, days overdue and a Return button](docs/overdue-mobile.png) |

| Holds queue (desktop) | Holds queue (phone, 390 px) |
|---|---|
| ![Holds page on desktop: place-a-hold form, ready-for-pickup table with copy, title, member, expiry and Lend/Cancel buttons, and FIFO waiting queue](docs/holds-desktop.png) | ![Holds page on a phone: place-a-hold form, ready-for-pickup card and waiting-queue card stacked](docs/holds-mobile.png) |

| Member with an overdue loan | Staff sign-in |
|---|---|
| ![Member page: one copy on loan, overdue, and a note that the member cannot borrow until it is returned](docs/member-detail-desktop.png) | ![Staff sign-in page with a password field](docs/login-desktop.png) |

| Bahasa Melayu UI — Katalog (desktop) | Bahasa Melayu UI — Kaunter (phone, 390 px) |
|---|---|
| ![Catalogue page in Bahasa Melayu on desktop with EN/BM language switcher](docs/catalogue-bm-desktop.png) | ![Lending desk in Bahasa Melayu on a phone with EN/BM language switcher](docs/desk-bm-mobile.png) |

| CSV import & export (desktop) | CSV import & export in BM (phone, 390 px) |
|---|---|
| ![Import and export page on desktop: CSV downloads for catalogue, members and overdue loans, plus bulk CSV upload/paste forms](docs/data-desktop.png) | ![Import and export page in Bahasa Melayu on a phone](docs/data-bm-mobile.png) |

## Run

```sh
uv sync
uv run python -m perpustakaan --seed     # http://127.0.0.1:8000, data in ./perpustakaan.db
```

`--seed` loads a made-up demo library (10 titles, 20 copies, 4 members, a few loans) only if the database is
empty. `--db PATH`, `--host` and `--port` change the database file and listen address. The server listens on
`127.0.0.1` only by default.

The catalogue is public. The lending desk and members pages need staff sign-in, which is **off until a staff
password is set** (there is no default password):

```sh
# Set a real staff password: prints a scrypt hash; put it in the environment, never in the repo.
uv run python -m perpustakaan hash-password
PERPUSTAKAAN_STAFF_PASSWORD_HASH='<printed hash>' uv run python -m perpustakaan --seed

# Local demo only: a random staff password is printed at startup. Refused unless listening on localhost.
uv run python -m perpustakaan --seed --dev-staff
```

## Bilingual UI (EN / BM)

Every page — public catalogue, staff sign-in, lending desk, members, holds, overdue list, confirmation banners and
circulation errors — supports **English** (`en`, default) and **Bahasa Melayu** (`ms`). Use the **EN / BM**
toggle in the header (`/lang/en`, `/lang/ms`, stored in an `HttpOnly; SameSite=Lax` cookie) or pass `?lang=ms`
/ `?lang=en` on any GET URL to override for a single request.

## What the catalogue shows

- One row per title: title, ISBN if it has one, author, language (Bahasa Melayu, English, 中文, தமிழ்) and
  availability: `2 of 3` on the shelf, `all 2 on loan` (or `all 2 out/held`), or `no copies`, plus hold counts when copies are on the hold shelf or members are waiting.
- A copy counts as on loan while its loan has no return date; returned loans do not.
- The line above the table sums the titles and copies shown, so a search shows the totals of its results.
- Search matches any part of the title, author or ISBN, ignoring case. `%` and `_` are searched as normal
  characters, not as wildcards. The search is a plain GET form, so it works without JavaScript and the result
  page can be bookmarked.

## Lending desk and members

- **Staff sign-in** (`/staff/login`): one staff password, checked against a scrypt hash from
  `PERPUSTAKAAN_STAFF_PASSWORD_HASH`. A successful sign-in sets a signed session cookie (HMAC-SHA256,
  `HttpOnly`, `SameSite=Lax`, `Secure` on HTTPS, 8 hours). The signing key is random for each server
  start, so a restart signs staff out. `/desk`, `/members`, `/members/<member no>`, `/holds` and `/overdue` redirect to the
  sign-in page when not signed in. Every POST form (sign-in, sign-out, lend, return, renew, place hold, cancel hold) carries a CSRF token that
  is checked on the server. After sign-in the browser only goes on to `/desk`, `/holds`, `/overdue` or a members page on this site.
- **Members** (`/members`): each member with copies on loan out of their loan limit, how many are overdue,
  and whether they can borrow. A member's page lists their current loans with lent and due dates, and Renew and Return buttons for each loan.
- **Lending desk** (`/desk`): lend a copy (member number + copy barcode), return a copy (barcode), look up
  whether a copy is on the shelf or who has it, and show a member's loans with Renew and Return buttons per copy.
  A refused lend, return or renewal shows the reason on the page.
- **Holds queue** (`/holds`): place a hold for a member on any title whose copies are all out or held, see copies
  **Ready for pickup** on the hold shelf (with Lend and Cancel buttons) and the FIFO **Waiting queue** (with
  queue position and Cancel). Active holds also appear on each member's page, and the navigation shows the active
  hold count next to **Holds**.
- **Overdue loans** (`/overdue`): every open loan whose due date is before today, most overdue first, with the
  member (linked to their page), title and copy barcode, lent and due dates, days overdue and a Return button.
  While signed in, the navigation shows the number of overdue loans next to **Overdue**.

Lending rules:

- A copy is on loan to at most one member. The checks and the new loan are saved in one transaction that takes
  SQLite's write lock (`BEGIN IMMEDIATE`), and a partial unique index (`loans(copy_id) WHERE returned_on IS
  NULL`) makes the database refuse a second open loan for the same copy. Databases created by the first version
  get the index when the app starts.
- A member can have at most their loan limit on loan (default 3).
- A member with an overdue loan (due date before today) cannot borrow until it is returned. A loan due today is
  not overdue.
- The due date is the loan date + 14 days.
- A loan can be renewed once. A renewal moves the due date 7 days later than the current due date (so a loan
  renewed before it is due keeps the days it had left). A loan that is already returned cannot be renewed, and
  neither can an overdue loan (due date before today); a loan due today can. The renewal is saved in one
  transaction that takes SQLite's write lock. New databases have a check that `renewed_count` is 0 or 1; because
  SQLite cannot add a check to an existing table, triggers refuse a `renewed_count` outside 0 to 1 and refuse
  lowering it. Databases from the earlier versions get the `renewed_count` and `renewed_on` columns when the app
  starts.
- A renewal is refused when someone is waiting in the hold queue for the title.
- **Holds**: FIFO per title. A hold can be placed only when no copy of the title is currently on the shelf, the
  member does not already hold the title, and the member does not already have a copy of it on loan. When a copy
  is returned and someone is waiting for its title, that copy is set aside on the hold shelf (`ready`) for the
  oldest waiting hold for 3 days (inclusive of the expiry date); nobody else can borrow it while ready. Lending
  it to the holding member fulfills the hold. If a ready hold expires or is cancelled, its copy advances to the
  next waiting hold (FIFO) or returns to the shelf. Partial unique indexes enforce at most one active hold per
  member per title and at most one ready hold per copy.

## Data

Tables: `titles`, `copies` (one barcode each), `members`, `loans` (a loan is open while `returned_on` is
empty) and `holds` (`waiting`, `ready`, `fulfilled`, `cancelled`, `expired`). Partial unique indexes allow only
one open loan per copy, one active hold per member per title, and one ready hold per copy. SQLite checks the language, the member loan limit (1 to 20) and that due and return dates are not before
the loan date. All demo titles, authors, members and ISBNs are invented; the ISBNs use the made-up prefix
`9780000000`.

## Stack

Python 3.13, [FastAPI](https://fastapi.tiangolo.com/), Jinja2 server-rendered pages, SQLAlchemy 2 with SQLite,
uvicorn. Development: pytest with FastAPI's test client, ruff (lint and format), uv with a lock file, and Playwright + `@axe-core/playwright` browser tests.

## Run with Docker

The container runs as a non-root user (`uid 10001`) with a read-only root filesystem, a persistent SQLite volume at `/data`, and a built-in `healthcheck` command (no `curl` in the image).

```sh
# 1. Build the image and generate a staff password hash (optional; without it staff pages stay locked)
docker compose build
export PERPUSTAKAAN_STAFF_PASSWORD_HASH="$(docker compose run --rm -T app hash-password <<< 'change-this-password')"

# 2. Start the server on http://127.0.0.1:8000
docker compose up -d
```

To pre-load the made-up demo library on first start, run once with `--seed`:

```sh
docker compose run --rm --service-ports app --host 0.0.0.0 --port 8000 --db /data/perpustakaan.db --seed
```

## Develop

```sh
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
```

Browser end-to-end and accessibility tests (Playwright + axe-core at 390 px and 1280 px against the real FastAPI server):

```sh
cd e2e
npm ci
npx playwright install chromium
npx playwright test
```

CI runs ruff, pytest and a server smoke test on Python 3.13, the full Playwright + axe suite at 390 px and 1280 px, and a Docker build and container smoke test.

## License

MIT
