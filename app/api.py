"""The API, for Babelcue and for tools by others. /api explains it, and /api/try is for trying it."""

import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app import export, view
from app.config import get_settings
from app.models import Title
from app.web import Db

# Swagger UI uses names of this form until it has read ours. If they are the same, pressing Execute
# very quickly works too.
router = APIRouter(prefix="/api/v1", generate_unique_id_function=lambda route: (
    "get" + re.sub(r"\W", "_", route.path_format)))
Answer = Literal["needed", "optional", "not_needed"]
Subtitles = Literal["separate", "forced", "burned_in", "missing"]


# What the answers look like. app/export.py fills them; what is not known is left out.
class CopyFacts(BaseModel):
    media: list[str] | None = Field(None, examples=[["Blu-ray"]])
    regions: list[str] | None = Field(None, examples=[["US"]])
    edition: str | None = Field(None, examples=["Extended Cut"])
    subtitles: Subtitles | None = None
    languages: list[str] | None = Field(None, examples=[["Italian"]])
    starts: list[int] | None = Field(None, examples=[[543]])


class Facts(BaseModel):
    verdict: Literal["needed", "optional", "not_needed", "probably_needed", "probably_optional",
                     "probably_not_needed", "single", "disagree", "none"] | None = Field(
        None, description="The label on the website. `single` is one unconfirmed report.")
    leaning: Answer | None = Field(None, description="What most reports say")
    reports: int | None = None
    verified: bool | None = Field(None, description="The person who runs the website has checked it")
    languages: list[str] | None = Field(None, description="Which other languages are spoken")
    starts: list[int] | None = Field(None, description="When another language is heard, in seconds")
    copies: list[CopyFacts] | None = None


class Episode(BaseModel):
    season: int | None = None
    episode: int | None = Field(None, description="Left out if it is about the whole season")


class Part(Facts, Episode):  # the fields of the last one come first
    pass


class Name(BaseModel):
    id: int
    kind: Literal["movie", "series"]
    name: str
    year: int | None = None
    imdb: str | None = Field(None, examples=["tt1160419"])
    tmdb: int | None = Field(None, description="Movies and shows are numbered separately")
    also: list[str] | None = Field(None, description="Other names, without capitals and punctuation")


class TitleFacts(Facts, Name):
    parts: list[Part] | None = Field(None, description="Only for shows: the facts for each episode")


class Results(BaseModel):
    count: int
    page: int
    pages: int
    titles: list[TitleFacts]


class Everything(BaseModel):
    format: int
    updated: str | None
    about: str
    titles: list[TitleFacts]


class Problem(BaseModel):
    detail: str


LIMITED = {429: {"model": Problem, "description": "Too many requests: wait as `Retry-After` says"}}
WRONG = {422: {"model": Problem, "description": "A value is not valid"}}


def lookup_limit(request: Request) -> None:
    if wait := request.app.state.lookup_limit.wait(request.state.caller):
        raise HTTPException(429, "Too many requests", {"Retry-After": str(wait)})


@router.get("/search", dependencies=[Depends(lookup_limit)], response_model=Results,
            response_model_exclude_unset=True, responses=LIMITED | WRONG, summary="Look up titles")
def search(
    s: Db,
    q: Annotated[str, Query(max_length=200, description="The name, or part of it",
                            examples=["dune"])] = "",
    year: Annotated[int | None, Query(ge=1800, le=2200, description="Most shows have none")] = None,
    imdb: Annotated[str | None, Query(pattern=r"^tt\d{7,9}$", description="Such as tt1160419")] = None,
    tmdb: Annotated[int | None, Query(ge=1, le=2**31 - 1, description=(
        "Movies and shows are numbered separately, so set `kind` too"))] = None,
    kind: Literal["movie", "series"] | None = None,
    status: Annotated[list[Literal["needed", "optional", "not_needed", "disagree"]], Query()] = [],  # noqa: B006
    subtitles: Annotated[list[Subtitles], Query(description=(
        "How a copy has them. `forced` is for lines marked as forced within the full track."))] = [],  # noqa: B006
    verified: Annotated[bool, Query(description="Only what has been verified")] = False,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
):
    """The best matches come first, 50 on a page. All fields are optional."""
    found = view.search(s, q.replace("\0", ""), view.Filters(
        kind or "", tuple(status), tuple(subtitles), verified, year, imdb, tmdb), page)
    others = export.other_names(s, [r.title.id for r in found.rows])
    return {"count": found.count, "page": page, "pages": -(-found.count // view.PAGE),
            "titles": [export.entry(r.title, others.get(r.title.id, [])) for r in found.rows]}


@router.get("/titles/{title_id}", dependencies=[Depends(lookup_limit)], response_model=TitleFacts,
            response_model_exclude_unset=True, summary="Get one title",
            responses=LIMITED | WRONG | {404: {"model": Problem, "description": "There is no such title"}})
def title(s: Db, title_id: Annotated[int, Path(ge=1, le=2**31 - 1, description="The `id` from a search")]):
    found = s.get(Title, title_id)
    if found is None or found.hidden or not found.reports:
        raise HTTPException(404, "There is no title with this number.")
    return export.entry(found, export.other_names(s, [title_id]).get(title_id, []))


@router.get("/titles.json", summary="Download everything", responses=LIMITED | {
    200: {"model": Everything}, 304: {"description": "Nothing has changed since your last copy"}})
def download(request: Request, s: Db):
    """All titles in one file. Send the `ETag` of your last copy as `If-None-Match`. It has a
    limit of its own: once a day is enough."""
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


@router.get("/openapi.json", include_in_schema=False)
def openapi():
    """Only these addresses: the pages and the admin area are not part of the API."""
    return get_openapi(title="Babelcue Index", version="1", routes=router.routes,
                       description="Which movies and shows need forced subtitles.",
                       servers=[{"url": get_settings().origin}])
