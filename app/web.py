"""The public pages and the download."""

import re
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import auth, db, export, view
from app.config import get_settings
from app.models import Title

router = APIRouter()
templates = Jinja2Templates(Path(__file__).parent / "templates")


def get_session():
    with db.session() as s:
        yield s


Db = Annotated[Session, Depends(get_session)]


def path_of(title: Title) -> str:
    return f"/title/{title.id}-{re.sub(r'[^a-z0-9]+', '-', title.key).strip('-') or 'title'}"


templates.env.globals.update(
    path_of=path_of, clock=view.clock, listing=view.listing, DELIVERY=view.DELIVERY,
    settings=get_settings)


def page(request: Request, name: str, status: int = 200, **values) -> Response:
    return templates.TemplateResponse(request, name, values, status_code=status)


@router.get("/")
def home(request: Request, s: Db):
    return page(request, "home.html", rows=view.recent(s), totals=view.totals(s))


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
    copies = [c for r in title.reports for c in r.copies]
    known = [c.delivery for c in copies if c.delivery]
    return page(
        request, "title.html", title=title, verdict=view.verdict_of(title), copies=copies,
        languages=view.languages_of(copies), starts=sorted({t for c in copies for t in c.starts}),
        all_burned_in=bool(known) and set(known) == {"burned_in"},
        seasons=view.seasons_of(title), from_sheet=any(r.source == "sheet" for r in title.reports),
        admin=auth.signed_in(request, s))


@router.get("/about")
def about(request: Request, s: Db):
    return page(request, "about.html", totals=view.totals(s), size=len(export.current(s).packed))


@router.get("/privacy")
def privacy(request: Request):
    return page(request, "privacy.html")


@router.get("/api/v1/titles.json")
def download(request: Request, s: Db):
    if wait := request.app.state.api_limit.wait(request.state.caller):
        return Response('{"detail":"Too many requests"}', 429, {"Retry-After": str(wait)},
                        "application/json")
    file = export.current(s)
    packed = "gzip" in request.headers.get("accept-encoding", "")
    headers = {"ETag": f'W/"{file.etag}"', "Cache-Control": "public, max-age=900",
               "Vary": "Accept-Encoding", "Access-Control-Allow-Origin": "*"}
    asked = request.headers.get("if-none-match", "")
    if asked.strip() == "*" or file.etag in re.findall(r'"([^"]*)"', asked):
        return Response(status_code=304, headers=headers)
    if packed:
        headers["Content-Encoding"] = "gzip"
    return Response(file.packed if packed else file.plain, 200, headers, "application/json")


@router.get("/robots.txt")
def robots():
    rule = "Disallow: /admin" if get_settings().allow_search_engines else "Disallow: /"
    return PlainTextResponse(f"User-agent: *\n{rule}\n")


@router.get("/healthz")
def healthz(s: Db):
    s.execute(text("SELECT 1"))
    return PlainTextResponse("ok")
