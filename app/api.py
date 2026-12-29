"""The API, for Babelcue and for tools by others. The /api page describes it."""

import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import Response

from app import export, view
from app.models import Title
from app.web import Db

router = APIRouter(prefix="/api/v1")


def lookup_limit(request: Request) -> None:
    if wait := request.app.state.lookup_limit.wait(request.state.caller):
        raise HTTPException(429, "Too many requests", {"Retry-After": str(wait)})


@router.get("/titles.json")
def download(request: Request, s: Db):
    if wait := request.app.state.api_limit.wait(request.state.caller):
        raise HTTPException(429, "Too many requests", {"Retry-After": str(wait)})
    file = export.current(s)
    packed = "gzip" in request.headers.get("accept-encoding", "")
    headers = {"ETag": f'W/"{file.etag}"', "Cache-Control": "public, max-age=900", "Vary": "Accept-Encoding"}
    asked = request.headers.get("if-none-match", "")
    if asked.strip() == "*" or file.etag in re.findall(r'"([^"]*)"', asked):
        return Response(status_code=304, headers=headers)
    if packed:
        headers["Content-Encoding"] = "gzip"
    return Response(file.packed if packed else file.plain, 200, headers, "application/json")


@router.get("/search", dependencies=[Depends(lookup_limit)])
def search(s: Db, q: Annotated[str, Query(max_length=200)] = "",
           year: Annotated[int | None, Query(ge=1800, le=2200)] = None,
           kind: Literal["movie", "series"] | None = None,
           status: Annotated[list[Literal["needed", "optional", "not_needed", "disagree"]], Query()] = [],  # noqa: B006
           subtitles: Annotated[list[Literal["separate", "forced", "burned_in", "missing"]], Query()] = [],  # noqa: B006
           verified: bool = False, page: Annotated[int, Query(ge=1, le=10_000)] = 1):
    found = view.search(s, q.replace("\0", ""), view.Filters(
        kind or "", tuple(status), tuple(subtitles), verified, year), page)
    others = export.other_names(s, [r.title.id for r in found.rows])
    return {"count": found.count, "page": page, "pages": -(-found.count // view.PAGE),
            "titles": [export.entry(r.title, others.get(r.title.id, [])) for r in found.rows]}


@router.get("/titles/{title_id}", dependencies=[Depends(lookup_limit)])
def title(s: Db, title_id: Annotated[int, Path(ge=1, le=2**31 - 1)]):
    found = s.get(Title, title_id)
    if found is None or found.hidden or not found.reports:
        raise HTTPException(404, "There is no title with this number.")
    return export.entry(found, export.other_names(s, [title_id]).get(title_id, []))
