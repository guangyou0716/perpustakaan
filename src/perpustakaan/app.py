"""FastAPI application."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from perpustakaan import seed
from perpustakaan.catalogue import list_titles
from perpustakaan.db import make_engine, make_session_factory

HERE = Path(__file__).parent
MAX_QUERY = 100

LANGUAGES = {"ms": "Bahasa Melayu", "en": "English", "zh": "中文", "ta": "தமிழ்"}

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


def create_app(db_path: str = "perpustakaan.db", seed_demo: bool = False) -> FastAPI:
    engine = make_engine(db_path)
    sessions = make_session_factory(engine)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if seed_demo:
            with sessions() as s:
                seed.load(s, date.today())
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
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals["languages"] = LANGUAGES

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        return response

    @app.get("/healthz", response_class=PlainTextResponse)
    def healthz() -> str:
        return "ok\n"

    @app.get("/", response_class=HTMLResponse)
    def catalogue(
        request: Request, q: str = Query("", max_length=MAX_QUERY)
    ) -> HTMLResponse:
        q = " ".join(q.split())
        with sessions() as s:
            rows = list_titles(s, q)
        totals = {
            "titles": len(rows),
            "copies": sum(r.copies for r in rows),
            "available": sum(r.available for r in rows),
        }
        return templates.TemplateResponse(
            request, "catalogue.html", {"rows": rows, "q": q, "totals": totals}
        )

    return app
