"""FastAPI application."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode

from fastapi import FastAPI, Query, Request
from fastapi.responses import (
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from perpustakaan import auth, circulation, seed
from perpustakaan.auth import LOGIN_CSRF_COOKIE, SESSION_COOKIE, Sessions, StaffSession
from perpustakaan.catalogue import list_titles
from perpustakaan.circulation import CirculationError
from perpustakaan.db import make_engine, make_session_factory

HERE = Path(__file__).parent
MAX_QUERY = 100
MAX_FORM_FIELD = 40

LANGUAGES = {"ms": "Bahasa Melayu", "en": "English", "zh": "中文", "ta": "தமிழ்"}

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}

DONE_MESSAGES = {
    "lent": "Lent {copy} ({title}) to {member}. Due {due}.",
    "returned": "Returned {copy} ({title}) from {member}.",
    "returned_held": "Returned {copy} ({title}) from {member}. Keep on hold shelf for {holder} until {expires}.",
    "renewed": "Renewed {copy} ({title}) for {member}. New due date {due}.",
    "hold_placed": "Placed hold on {title} for {member}.",
    "hold_cancelled": "Cancelled hold on {title} for {member}.",
    "hold_cancelled_promoted": "Cancelled hold on {title} for {member}. Copy {copy} is now on the hold shelf for {holder} until {expires}.",
}


MAX_FORM_BYTES = 4096


async def read_form(request: Request) -> dict[str, str]:
    """Read a small application/x-www-form-urlencoded body (no python-multipart needed)."""
    if not request.headers.get("content-type", "").startswith(
        "application/x-www-form-urlencoded"
    ):
        return {}
    body = await request.body()
    if len(body) > MAX_FORM_BYTES:
        return {}
    parsed = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
    return {k: v[0][:200] for k, v in parsed.items()}


def safe_next(target: str | None) -> str:
    """Only allow redirects to staff pages on this site."""
    if (
        target
        and target.startswith("/")
        and not target.startswith("//")
        and chr(92) not in target
        and not any(ord(ch) < 0x20 for ch in target)
    ):
        path = target.split("?", 1)[0]
        if path in ("/desk", "/members", "/overdue", "/holds") or path.startswith(
            "/members/"
        ):
            return target
    return "/desk"


def create_app(
    db_path: str = "perpustakaan.db",
    seed_demo: bool = False,
    staff_password_hash: str | None = None,
    session_secret: bytes | None = None,
    today: Callable[[], date] = date.today,
) -> FastAPI:
    engine = make_engine(db_path)
    sessions = make_session_factory(engine)
    if staff_password_hash is None:
        staff_password_hash = os.environ.get("PERPUSTAKAAN_STAFF_PASSWORD_HASH") or None
    if staff_password_hash is not None and not auth.valid_hash_format(
        staff_password_hash
    ):
        raise ValueError(
            "PERPUSTAKAAN_STAFF_PASSWORD_HASH is not a hash made by "
            "'python -m perpustakaan hash-password'"
        )
    staff_sessions = Sessions(session_secret)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if seed_demo:
            with sessions() as s:
                seed.load(s, today())
        yield
        engine.dispose()

    app = FastAPI(
        title="perpustakaan",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.sessions = sessions
    app.state.staff_enabled = staff_password_hash is not None
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals["languages"] = LANGUAGES

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        if request.url.path.startswith(
            ("/desk", "/members", "/staff", "/overdue", "/holds")
        ):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    def staff_session(request: Request) -> StaffSession | None:
        return staff_sessions.read(request.cookies.get(SESSION_COOKIE))

    def render(
        request: Request,
        name: str,
        context: dict,
        status_code: int = 200,
        staff: StaffSession | None = None,
    ) -> HTMLResponse:
        overdue_count = None
        holds_count = None
        if staff is not None:
            day = today()
            with sessions() as s:
                overdue_count = circulation.count_overdue(s, day)
                holds_count = circulation.count_active_holds(s, day)
        context = {
            "overdue_count": overdue_count,
            "holds_count": holds_count,
            "staff": staff,
            "staff_enabled": app.state.staff_enabled,
            "csrf": staff.csrf if staff else "",
            **context,
        }
        return templates.TemplateResponse(
            request, name, context, status_code=status_code
        )

    def to_login(request: Request) -> RedirectResponse:
        target = request.url.path
        if request.url.query:
            target += "?" + request.url.query
        return RedirectResponse(
            "/staff/login?" + urlencode({"next": target}), status_code=303
        )

    def csrf_failed(request: Request, staff: StaffSession | None) -> HTMLResponse:
        return render(
            request,
            "message.html",
            {
                "heading": "Form expired",
                "message": "This form could not be verified. Go back, reload the page and try again.",
            },
            status_code=403,
            staff=staff,
        )

    def secure_cookie(request: Request) -> bool:
        return request.url.scheme == "https"

    def format_done(
        done: str,
        *,
        c: str = "",
        m: str = "",
        due: str = "",
        t: str = "",
        h: str = "",
        exp: str = "",
    ) -> str | None:
        if done not in DONE_MESSAGES:
            return None
        title = ""
        if c:
            with sessions() as s:
                found = circulation.find_copy(
                    s, circulation.normalise(c, circulation.MAX_BARCODE)
                )
                title = found.title.title if found else ""
        elif t:
            try:
                title_id = int(t)
            except ValueError:
                title_id = 0
            if title_id > 0:
                with sessions() as s:
                    found_title = circulation.find_title(s, title_id)
                    title = found_title.title if found_title else ""
        if not c and not title:
            return None
        return DONE_MESSAGES[done].format(
            copy=c, title=title, member=m, due=due, holder=h, expires=exp
        )

    # ---- public catalogue -------------------------------------------------

    @app.get("/healthz", response_class=PlainTextResponse)
    def healthz() -> str:
        return "ok\n"

    @app.get("/", response_class=HTMLResponse)
    def catalogue(
        request: Request, q: str = Query("", max_length=MAX_QUERY)
    ) -> HTMLResponse:
        q = " ".join(q.split())
        with sessions() as s:
            rows = list_titles(s, q, today=today())
        totals = {
            "titles": len(rows),
            "copies": sum(r.copies for r in rows),
            "available": sum(r.available for r in rows),
        }
        return render(
            request,
            "catalogue.html",
            {"rows": rows, "q": q, "totals": totals},
            staff=staff_session(request),
        )

    # ---- staff sign-in ----------------------------------------------------

    def login_page(
        request: Request,
        next_url: str,
        error: str | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        token = request.cookies.get(LOGIN_CSRF_COOKIE) or auth.new_token()
        response = render(
            request,
            "login.html",
            {"login_csrf": token, "next": next_url, "error": error},
            status_code=status_code,
        )
        response.set_cookie(
            LOGIN_CSRF_COOKIE,
            token,
            httponly=True,
            samesite="lax",
            secure=secure_cookie(request),
            max_age=3600,
        )
        return response

    @app.get("/staff/login", response_class=HTMLResponse)
    def login_form(request: Request, next: str = Query("/desk", max_length=200)):
        if staff_session(request) is not None:
            return RedirectResponse(safe_next(next), status_code=303)
        return login_page(request, safe_next(next))

    @app.post("/staff/login", response_class=HTMLResponse)
    async def login(request: Request):
        form = await read_form(request)
        password = form.get("password", "")
        csrf_token = form.get("csrf_token", "")
        next = form.get("next", "/desk")[:200]
        next_url = safe_next(next)
        if not auth.tokens_match(csrf_token, request.cookies.get(LOGIN_CSRF_COOKIE)):
            return csrf_failed(request, None)
        if staff_password_hash is None:
            return login_page(
                request,
                next_url,
                "Staff sign-in is not set up on this server.",
                status_code=403,
            )
        if not auth.verify_password(password, staff_password_hash):
            return login_page(request, next_url, "Wrong password.", status_code=200)
        cookie, _ = staff_sessions.issue()
        response = RedirectResponse(next_url, status_code=303)
        response.set_cookie(
            SESSION_COOKIE,
            cookie,
            httponly=True,
            samesite="lax",
            secure=secure_cookie(request),
            max_age=auth.SESSION_SECONDS,
        )
        response.delete_cookie(LOGIN_CSRF_COOKIE)
        return response

    @app.post("/staff/logout")
    async def logout(request: Request):
        csrf_token = (await read_form(request)).get("csrf_token", "")
        staff = staff_session(request)
        if staff is None:
            return RedirectResponse("/", status_code=303)
        if not auth.tokens_match(csrf_token, staff.csrf):
            return csrf_failed(request, staff)
        response = RedirectResponse("/", status_code=303)
        response.delete_cookie(SESSION_COOKIE)
        return response

    # ---- members ----------------------------------------------------------

    @app.get("/members", response_class=HTMLResponse)
    def members(request: Request):
        staff = staff_session(request)
        if staff is None:
            return to_login(request)
        day = today()
        with sessions() as s:
            rows = circulation.list_members(s, day)
        return render(
            request, "members.html", {"rows": rows, "today": day}, staff=staff
        )

    def member_page(
        request: Request,
        staff: StaffSession,
        member_no: str,
        *,
        error: str | None = None,
        done: str | None = None,
    ) -> HTMLResponse:
        day = today()
        member_no = circulation.normalise(member_no, circulation.MAX_MEMBER_NO)
        with sessions() as s:
            circulation.expire_ready_holds(s, day)
            member = circulation.find_member(s, member_no)
            loans = circulation.open_loans_for_member(s, member.id) if member else []
            holds = (
                circulation.active_holds_for_member(s, member.id, day) if member else []
            )
            if member is not None:
                s.expunge_all()
        if member is None:
            return render(
                request,
                "message.html",
                {
                    "heading": "Member not found",
                    "message": f"No member has the number {member_no}.",
                },
                status_code=404,
                staff=staff,
            )
        overdue = sum(1 for loan in loans if loan.due_on < day)
        return render(
            request,
            "member.html",
            {
                "member": member,
                "loans": loans,
                "holds": holds,
                "overdue": overdue,
                "today": day,
                "error": error,
                "done": done,
            },
            staff=staff,
        )

    @app.get("/members/{member_no}", response_class=HTMLResponse)
    def member_detail(
        request: Request,
        member_no: str,
        done: str = Query("", max_length=30),
        c: str = Query("", max_length=MAX_FORM_FIELD),
        m: str = Query("", max_length=MAX_FORM_FIELD),
        due: str = Query("", max_length=10),
        t: str = Query("", max_length=10),
        h: str = Query("", max_length=MAX_FORM_FIELD),
        exp: str = Query("", max_length=10),
    ):
        staff = staff_session(request)
        if staff is None:
            return to_login(request)
        message = format_done(done, c=c, m=m, due=due, t=t, h=h, exp=exp)
        return member_page(request, staff, member_no, done=message)

    # ---- renewals and overdue list ----------------------------------------

    def back_target(form: dict[str, str], fallback: str) -> str:
        """Where to go after an action: the page the form was on, if allowed."""
        target = form.get("back", "")[:200]
        if not target:
            return fallback
        allowed = safe_next(target)
        return allowed if allowed == target else fallback

    def action_error(
        request: Request,
        staff: StaffSession,
        back: str,
        message: str,
    ) -> HTMLResponse:
        """Show a refused action on the page the form was on (status 200, role=alert)."""
        path = back.split("?", 1)[0]
        if path == "/overdue":
            return overdue_page(request, staff, error=message)
        if path == "/holds":
            return holds_page(request, staff, error=message)
        if path.startswith("/members/"):
            member_no = path[len("/members/") :]
            response = member_page(request, staff, member_no, error=message)
            if response.status_code != 404:
                return response
        return desk_page(request, staff, renew_error=message)

    @app.post("/desk/renew", response_class=HTMLResponse)
    async def desk_renew(request: Request):
        form = await read_form(request)
        barcode = form.get("barcode", "")[:MAX_FORM_FIELD]
        csrf_token = form.get("csrf_token", "")
        staff = staff_session(request)
        if staff is None:
            return to_login(request)
        if not auth.tokens_match(csrf_token, staff.csrf):
            return csrf_failed(request, staff)
        back = back_target(form, "/desk")
        try:
            with sessions() as s:
                loan = circulation.renew(s, barcode, today())
                params = {
                    "done": "renewed",
                    "c": loan.copy.barcode,
                    "m": loan.member.member_no,
                    "due": loan.due_on.isoformat(),
                }
                member_no = loan.member.member_no
        except CirculationError as exc:
            return action_error(request, staff, back, str(exc))
        target = back.split("?", 1)[0]
        if target == "/desk":
            params["member"] = member_no
        return RedirectResponse(target + "?" + urlencode(params, quote_via=quote), 303)

    def overdue_page(
        request: Request,
        staff: StaffSession,
        *,
        error: str | None = None,
        done: str | None = None,
    ) -> HTMLResponse:
        day = today()
        with sessions() as s:
            rows = circulation.overdue_loans(s, day)
        return render(
            request,
            "overdue.html",
            {"rows": rows, "today": day, "error": error, "done": done},
            staff=staff,
        )

    @app.get("/overdue", response_class=HTMLResponse)
    def overdue(
        request: Request,
        done: str = Query("", max_length=30),
        c: str = Query("", max_length=MAX_FORM_FIELD),
        m: str = Query("", max_length=MAX_FORM_FIELD),
        h: str = Query("", max_length=MAX_FORM_FIELD),
        exp: str = Query("", max_length=10),
    ):
        staff = staff_session(request)
        if staff is None:
            return to_login(request)
        message = format_done(done, c=c, m=m, h=h, exp=exp)
        return overdue_page(request, staff, done=message)

    # ---- holds queue ------------------------------------------------------

    def holds_page(
        request: Request,
        staff: StaffSession,
        *,
        member_no: str = "",
        selected_title_id: int = 0,
        error: str | None = None,
        done: str | None = None,
    ) -> HTMLResponse:
        day = today()
        with sessions() as s:
            ready_holds, waiting_holds = circulation.list_active_holds(s, day)
            titles = list_titles(s, today=day)
        return render(
            request,
            "holds.html",
            {
                "today": day,
                "ready_holds": ready_holds,
                "waiting_holds": waiting_holds,
                "titles": titles,
                "member_no": member_no,
                "selected_title_id": selected_title_id,
                "error": error,
                "done": done,
            },
            staff=staff,
        )

    @app.get("/holds", response_class=HTMLResponse)
    def holds(
        request: Request,
        done: str = Query("", max_length=30),
        c: str = Query("", max_length=MAX_FORM_FIELD),
        m: str = Query("", max_length=MAX_FORM_FIELD),
        due: str = Query("", max_length=10),
        t: str = Query("", max_length=10),
        h: str = Query("", max_length=MAX_FORM_FIELD),
        exp: str = Query("", max_length=10),
    ):
        staff = staff_session(request)
        if staff is None:
            return to_login(request)
        message = format_done(done, c=c, m=m, due=due, t=t, h=h, exp=exp)
        return holds_page(request, staff, done=message)

    @app.post("/holds/place", response_class=HTMLResponse)
    async def holds_place(request: Request):
        form = await read_form(request)
        member_no = form.get("member_no", "")[:MAX_FORM_FIELD]
        raw_title_id = form.get("title_id", "")[:10]
        csrf_token = form.get("csrf_token", "")
        staff = staff_session(request)
        if staff is None:
            return to_login(request)
        if not auth.tokens_match(csrf_token, staff.csrf):
            return csrf_failed(request, staff)
        try:
            title_id = int(raw_title_id)
        except ValueError:
            return holds_page(
                request,
                staff,
                member_no=member_no,
                error="Choose a title to hold.",
            )
        try:
            with sessions() as s:
                hold = circulation.place_hold(s, member_no, title_id, today())
                params = {
                    "done": "hold_placed",
                    "t": str(hold.title_id),
                    "m": hold.member.member_no,
                }
        except CirculationError as exc:
            return holds_page(
                request,
                staff,
                member_no=member_no,
                selected_title_id=title_id,
                error=str(exc),
            )
        return RedirectResponse("/holds?" + urlencode(params, quote_via=quote), 303)

    @app.post("/holds/{hold_id}/cancel", response_class=HTMLResponse)
    async def holds_cancel(request: Request, hold_id: int):
        form = await read_form(request)
        csrf_token = form.get("csrf_token", "")
        staff = staff_session(request)
        if staff is None:
            return to_login(request)
        if not auth.tokens_match(csrf_token, staff.csrf):
            return csrf_failed(request, staff)
        back = back_target(form, "/holds")
        try:
            with sessions() as s:
                hold, promoted = circulation.cancel_hold(s, hold_id, today())
                if promoted is not None and promoted.copy is not None:
                    assert promoted.expires_on is not None
                    params = {
                        "done": "hold_cancelled_promoted",
                        "t": str(hold.title_id),
                        "m": hold.member.member_no,
                        "c": promoted.copy.barcode,
                        "h": promoted.member.member_no,
                        "exp": promoted.expires_on.isoformat(),
                    }
                else:
                    params = {
                        "done": "hold_cancelled",
                        "t": str(hold.title_id),
                        "m": hold.member.member_no,
                    }
        except CirculationError as exc:
            return action_error(request, staff, back, str(exc))
        target = back.split("?", 1)[0]
        return RedirectResponse(target + "?" + urlencode(params, quote_via=quote), 303)

    # ---- lending desk -----------------------------------------------------

    def desk_page(
        request: Request,
        staff: StaffSession,
        *,
        member_no: str = "",
        barcode: str = "",
        return_barcode: str = "",
        lend_error: str | None = None,
        return_error: str | None = None,
        renew_error: str | None = None,
        done: str | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        day = today()
        member = None
        member_loans: list = []
        lookup_error = None
        copy = None
        copy_loan = None
        copy_hold = None
        with sessions() as s:
            circulation.expire_ready_holds(s, day)
            if member_no:
                member_no = circulation.normalise(member_no, circulation.MAX_MEMBER_NO)
                member = circulation.find_member(s, member_no)
                if member is None:
                    lookup_error = f"No member has the number {member_no}."
                else:
                    member_loans = circulation.open_loans_for_member(s, member.id)
            if return_barcode and not return_error:
                key = circulation.normalise(return_barcode, circulation.MAX_BARCODE)
                copy = circulation.find_copy(s, key)
                if copy is not None:
                    copy_loan = circulation.open_loan_for_copy(s, copy.id)
                    if copy_loan is None:
                        copy_hold = circulation.ready_hold_for_copy(s, copy.id)
            s.expunge_all()
        overdue = sum(1 for loan in member_loans if loan.due_on < day)
        return render(
            request,
            "desk.html",
            {
                "today": day,
                "member_no": member_no,
                "barcode": barcode,
                "return_barcode": return_barcode,
                "member": member,
                "member_loans": member_loans,
                "overdue": overdue,
                "lookup_error": lookup_error,
                "copy": copy,
                "copy_loan": copy_loan,
                "copy_hold": copy_hold,
                "lend_error": lend_error,
                "return_error": return_error,
                "renew_error": renew_error,
                "done": done,
            },
            status_code=status_code,
            staff=staff,
        )

    @app.get("/desk", response_class=HTMLResponse)
    def desk(
        request: Request,
        member: str = Query("", max_length=MAX_FORM_FIELD),
        copy: str = Query("", max_length=MAX_FORM_FIELD),
        done: str = Query("", max_length=30),
        c: str = Query("", max_length=MAX_FORM_FIELD),
        m: str = Query("", max_length=MAX_FORM_FIELD),
        due: str = Query("", max_length=10),
        h: str = Query("", max_length=MAX_FORM_FIELD),
        exp: str = Query("", max_length=10),
    ):
        staff = staff_session(request)
        if staff is None:
            return to_login(request)
        message = format_done(done, c=c, m=m, due=due, h=h, exp=exp)
        return desk_page(
            request, staff, member_no=member, return_barcode=copy, done=message
        )

    @app.post("/desk/lend", response_class=HTMLResponse)
    async def desk_lend(request: Request):
        form = await read_form(request)
        member_no = form.get("member_no", "")[:MAX_FORM_FIELD]
        barcode = form.get("barcode", "")[:MAX_FORM_FIELD]
        csrf_token = form.get("csrf_token", "")
        staff = staff_session(request)
        if staff is None:
            return to_login(request)
        if not auth.tokens_match(csrf_token, staff.csrf):
            return csrf_failed(request, staff)
        back = back_target(form, "/desk")
        try:
            with sessions() as s:
                loan = circulation.lend(s, member_no, barcode, today())
                params = {
                    "done": "lent",
                    "c": loan.copy.barcode,
                    "m": loan.member.member_no,
                    "due": loan.due_on.isoformat(),
                }
                lent_member = loan.member.member_no
        except CirculationError as exc:
            path = back.split("?", 1)[0]
            if path != "/desk":
                return action_error(request, staff, back, str(exc))
            return desk_page(
                request,
                staff,
                member_no=member_no,
                barcode=barcode,
                lend_error=str(exc),
                status_code=200,
            )
        target = back.split("?", 1)[0]
        if target == "/desk":
            params["member"] = lent_member
        return RedirectResponse(target + "?" + urlencode(params, quote_via=quote), 303)

    @app.post("/desk/return", response_class=HTMLResponse)
    async def desk_return(request: Request):
        form = await read_form(request)
        barcode = form.get("barcode", "")[:MAX_FORM_FIELD]
        csrf_token = form.get("csrf_token", "")
        staff = staff_session(request)
        if staff is None:
            return to_login(request)
        if not auth.tokens_match(csrf_token, staff.csrf):
            return csrf_failed(request, staff)
        back = back_target(form, "/desk")
        try:
            with sessions() as s:
                loan = circulation.return_copy(s, barcode, today())
                ready_hold = circulation.ready_hold_for_copy(s, loan.copy_id)
                if ready_hold is not None:
                    assert ready_hold.expires_on is not None
                    params = {
                        "done": "returned_held",
                        "c": loan.copy.barcode,
                        "m": loan.member.member_no,
                        "h": ready_hold.member.member_no,
                        "exp": ready_hold.expires_on.isoformat(),
                    }
                else:
                    params = {
                        "done": "returned",
                        "c": loan.copy.barcode,
                        "m": loan.member.member_no,
                    }
        except CirculationError as exc:
            path = back.split("?", 1)[0]
            if path == "/overdue":
                return overdue_page(request, staff, error=str(exc))
            if path.startswith("/members/"):
                response = member_page(
                    request, staff, path[len("/members/") :], error=str(exc)
                )
                if response.status_code != 404:
                    return response
            return desk_page(
                request,
                staff,
                return_barcode=barcode,
                return_error=str(exc),
                status_code=200,
            )
        target = back.split("?", 1)[0]
        if target == "/desk" and "member=" in back:
            member_q = parse_qs(back.split("?", 1)[1]).get("member", [""])[0]
            if member_q:
                params["member"] = member_q[:MAX_FORM_FIELD]
        return RedirectResponse(target + "?" + urlencode(params, quote_via=quote), 303)

    return app
