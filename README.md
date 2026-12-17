# perpustakaan

A lending desk for small community libraries, school resource centres (*pusat sumber sekolah*) and reading
corners. This first version shows the **catalogue**: every title with how many of its copies are on the shelf,
and a search by title, author or ISBN.

> Status: early MVP. Working now: catalogue with availability and search. Not built yet: members, lending and
> returns, renewals, overdue list, holds, staff sign-in. There is no hosted demo (it is a server app with a
> SQLite database); run it locally as below.

## Screenshots

| Catalogue (desktop) | Catalogue (phone, 390 px) |
|---|---|
| ![Catalogue page on desktop: ten made-up titles with author, language and how many copies are on the shelf](docs/catalogue-desktop.png) | ![Catalogue page on a phone: each title shown as a card with author, language and availability](docs/catalogue-mobile.png) |

## Run

```sh
uv sync
uv run python -m perpustakaan --seed     # http://127.0.0.1:8000, data in ./perpustakaan.db
```

`--seed` loads a made-up demo library (10 titles, 20 copies, 4 members, a few loans) only if the database is
empty. `--db PATH`, `--host` and `--port` change the database file and listen address. The server listens on
`127.0.0.1` only by default.

## What the catalogue shows

- One row per title: title, ISBN if it has one, author, language (Bahasa Melayu, English, 中文, தமிழ்) and
  availability: `2 of 3` on the shelf, `all 2 on loan`, or `no copies`.
- A copy counts as on loan while its loan has no return date; returned loans do not.
- The line above the table sums the titles and copies shown, so a search shows the totals of its results.
- Search matches any part of the title, author or ISBN, ignoring case. `%` and `_` are searched as normal
  characters, not as wildcards. The search is a plain GET form, so it works without JavaScript and the result
  page can be bookmarked.

## Data

Tables: `titles`, `copies` (one barcode each), `members` and `loans` (a loan is open while `returned_on` is
empty). SQLite checks the language, the member loan limit (1 to 20) and that due and return dates are not before
the loan date. All demo titles, authors, members and ISBNs are invented; the ISBNs use the made-up prefix
`9780000000`.

## Stack

Python 3.13, [FastAPI](https://fastapi.tiangolo.com/), Jinja2 server-rendered pages, SQLAlchemy 2 with SQLite,
uvicorn. Development: pytest with FastAPI's test client, ruff (lint and format), uv with a lock file.

## Develop

```sh
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
```

CI runs the same checks on Python 3.13 and smoke-tests the server with the demo library (`/healthz`, the
catalogue, a search and the stylesheet).

## License

MIT
