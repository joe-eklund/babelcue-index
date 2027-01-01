"""The public pages and the download."""

import re
from datetime import date
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import auth, banner, db, details, export, sheet, view
from app.config import get_settings
from app.models import Title

router = APIRouter()
PRIVACY_CHANGED = date(2026, 12, 28)  # when the text of the Privacy page last changed
templates = Jinja2Templates(Path(__file__).parent / "templates")


def get_session(request: Request):
    with db.session() as s:
        banner.refresh(s)
        details.refresh(s)
        if not request.url.path.startswith("/admin") and sheet.state(s).hidden:
            s.info[sheet.WITHOUT] = True
        request.state.admin = auth.signed_in(request, s)  # for the link at the top of every page
        yield s


Db = Annotated[Session, Depends(get_session)]


def path_of(title: Title) -> str:
    return f"/title/{title.id}-{re.sub(r'[^a-z0-9]+', '-', title.key).strip('-') or 'title'}"


templates.env.globals.update(
    path_of=path_of, clock=view.clock, listing=view.listing, DELIVERY=view.DELIVERY,
    settings=get_settings, banner=banner.current, details=details.current,
    paragraphs=details.paragraphs)


def page(request: Request, name: str, status: int = 200, **values) -> Response:
    return templates.TemplateResponse(request, name, values, status_code=status)


@router.get("/")
def home(request: Request, s: Db):
    days, _ = view.news(s, count=8)
    news = [r for _, rows in days for r in rows]
    return page(request, "home.html", rows=news or view.recent(s), news=bool(news), totals=view.totals(s))


@router.get("/recent")
def recent(request: Request, s: Db, number: Annotated[int, Query(alias="page", ge=1, le=10_000)] = 1):
    days, count = view.news(s, number)
    return page(request, "recent.html", days=days, number=number, pages=-(-count // view.PAGE))


def _picked(values: list[str], known: dict[str, str]) -> tuple[str, ...]:
    return tuple(k for k in known if k in values)


@router.get("/search")
def search(request: Request, s: Db, q: Annotated[str, Query(max_length=200)] = "", kind: str = "",
           status: Annotated[list[str], Query()] = [], delivery: Annotated[list[str], Query()] = [],  # noqa: B006
           verified: str = "", number: Annotated[int, Query(alias="page", ge=1, le=10_000)] = 1):
    filters = view.Filters(kind if kind in ("movie", "series") else "", _picked(status, view.STATUS),
                           _picked(delivery, view.DELIVERY), verified == "yes")
    found = view.search(s, q.replace("\0", ""), filters, number)

    def address(page: int = 1, **change) -> str:
        """This search with something changed. A value in a list is switched on or off."""
        values = {"q": q, "kind": filters.kind, "status": filters.status, "delivery": filters.delivery,
                  "verified": "yes" if filters.verified else "", "page": page if page > 1 else ""}
        for name, value in change.items():
            now = values[name]
            if value is None:
                values[name] = ()
                continue
            values[name] = tuple(x for x in now if x != value) + (value,) * (value not in now) \
                if isinstance(now, tuple) else value
        return "/search?" + urlencode({k: v for k, v in values.items() if v}, doseq=True)

    return page(request, "search.html", found=found, q=q, filters=filters, number=number,
                address=address, STATUS=view.STATUS, pages=-(-found.count // view.PAGE))


@router.get("/title/{name}")
def title(request: Request, s: Db, name: str):
    found = re.match(r"\d{1,9}", name)
    title = view.one(s, int(found[0])) if found else None
    if not title:
        raise HTTPException(404)
    if request.url.path != path_of(title):
        return RedirectResponse(path_of(title), 301)
    copies = view.distinct([c for r in title.reports for c in r.copies])
    known = [c.way for c in copies if c.way]
    return page(
        request, "title.html", title=title, verdict=view.verdict_of(title), copies=copies,
        languages=view.languages_of(copies), starts=sorted({t for c in copies for t in c.starts}),
        all_burned_in=bool(known) and set(known) == {"burned_in"},
        seasons=view.seasons_of(title), from_sheet=any(r.source == "sheet" for r in title.reports),
        corrected=any(r.corrected_from for r in title.reports),
        only_sheet=all(r.source == "sheet" for r in title.reports),
        sheet_gone=sheet.state(s).retired)


@router.get("/about")
def about(request: Request, s: Db):
    return page(request, "about.html", labels=view.examples(), totals=view.totals(s),
                sheet_gone=sheet.state(s).retired,
                from_sheet=sheet.shown(s), size=len(export.current(s).packed))


@router.get("/api")
def api_page(request: Request, s: Db):
    return page(request, "api.html", size=len(export.current(s).packed), DELIVERIES=view.DELIVERY)


@router.get("/api/try")
def try_api(request: Request, s: Db):
    return page(request, "api-try.html")


@router.get("/privacy")
def privacy(request: Request, s: Db):
    return page(request, "privacy.html", CHANGED=PRIVACY_CHANGED)


@router.get("/robots.txt")
def robots():
    rule = "Disallow: /admin" if get_settings().allow_search_engines else "Disallow: /"
    return PlainTextResponse(f"User-agent: *\n{rule}\n")


@router.get("/healthz")
def healthz(s: Db):
    s.execute(text("SELECT 1"))
    return PlainTextResponse("ok")
