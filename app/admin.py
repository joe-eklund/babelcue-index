"""The admin area. Everything here but signing in needs a session."""

import re
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import selectinload

from app import auth, numbers, sheet, store, view
from app.config import get_settings
from app.models import AdminLog, Change, Copy, News, Passkey, Report, Title
from app.verdict import ANSWERS
from app.web import Db, page, path_of

public = APIRouter(prefix="/admin")
MEDIA = ["Blu-ray", "UHD", "DVD", "Streaming", "TV"]


def need_session(request: Request, s: Db) -> None:
    if not auth.signed_in(request, s):
        raise HTTPException(303, headers={"Location": "/admin/sign-in"})


private = APIRouter(prefix="/admin", dependencies=[Depends(need_session)])


def _slow_down(request: Request) -> None:
    if wait := request.app.state.sign_in_limit.wait(request.state.caller):
        raise HTTPException(429, "Too many tries. Please wait a while.", {"Retry-After": str(wait)})


def _with_session(token: str) -> Response:
    response = Response('{"to":"/admin"}', media_type="application/json")
    settings = get_settings()
    response.set_cookie(auth.COOKIE, token, max_age=settings.session_days * 86400, httponly=True,
                        secure=settings.secure, samesite="strict")
    return response


def _json(text: str) -> Response:
    return Response(text, media_type="application/json")


@public.get("/sign-in")
def sign_in(request: Request):
    return page(request, "admin/sign-in.html", setup=False)


@public.get("/setup")
def setup(request: Request):
    return page(request, "admin/sign-in.html", setup=True)


@public.post("/sign-in/options", dependencies=[Depends(_slow_down)])
def sign_in_options(s: Db):
    options = auth.sign_in_options(s)
    s.commit()
    return _json(options)


@public.post("/sign-in", dependencies=[Depends(_slow_down)])
def finish_sign_in(s: Db, credential: Annotated[dict, Body(embed=True)]):
    token = auth.finish_sign_in(s, credential)
    s.commit()
    return _with_session(token)


@public.post("/setup/options", dependencies=[Depends(_slow_down)])
def setup_options(s: Db, token: Annotated[str, Body(embed=True)]):
    options = auth.setup_options(s, token)
    s.commit()
    return _json(options)


@public.post("/setup", dependencies=[Depends(_slow_down)])
def finish_setup(s: Db, token: Annotated[str, Body()], credential: Annotated[dict, Body()],
                 name: Annotated[str, Body()] = ""):
    session = auth.finish_setup(s, token, name, credential)
    store.log(s, "Added a passkey")
    s.commit()
    return _with_session(session)


def _back(to: str) -> RedirectResponse:
    parts = urlsplit(to.replace("\\", "/"))
    if parts.scheme or parts.netloc:  # only ever to a page of this website
        raise HTTPException(400)
    return RedirectResponse(to, 303)


@private.post("/sign-out")
def sign_out(request: Request, s: Db, everywhere: Annotated[bool, Form()] = False):
    auth.end_sessions(s, None if everywhere else request.cookies[auth.COOKIE])
    s.commit()
    return _back("/")


# Looked up without a clear result, so the admin has to say.
UNCLEAR = (Title.numbers_from.is_(None), Title.numbers_checked_at.is_not(None), ~Title.hidden,
           Title.reports.any())


@private.get("/numbers")
def numbers_list(request: Request, s: Db, number: Annotated[int, Query(alias="page", ge=1, le=10_000)] = 1):
    def count(*which) -> int:
        return s.scalar(select(func.count()).select_from(Title).where(*which))

    unclear = count(*UNCLEAR)
    # Those with something to choose from come first: they are quick.
    titles = s.scalars(select(Title).where(*UNCLEAR).order_by(
        func.jsonb_array_length(Title.numbers_found) == 0, Title.key, Title.id)
        .limit(view.PAGE).offset((number - 1) * view.PAGE)).all()
    offered = {m["tmdb"] for t in titles for m in t.numbers_found or []}
    taken = {(t.kind, t.tmdb): t for t in s.scalars(select(Title).where(Title.tmdb.in_(offered)))}
    return page(
        request, "admin/numbers.html", count=unclear, number=number, pages=-(-unclear // view.PAGE),
        have=count(or_(Title.imdb.is_not(None), Title.tmdb.is_not(None))),
        waiting=count(Title.numbers_from.is_(None), Title.numbers_checked_at.is_(None), ~Title.hidden,
                      Title.reports.any()),
        titles=titles, taken=taken)


@private.post("/title/{title_id}/numbers")
def set_numbers(s: Db, title_id: int, text: Annotated[str, Form(max_length=500)] = "",
                none: Annotated[bool, Form()] = False, again: Annotated[bool, Form()] = False,
                back: Annotated[int | None, Form()] = None):
    title = _title(s, title_id)
    title.imdb = title.tmdb = None
    if not none and not again:
        try:
            title.imdb, title.tmdb = numbers.parse(text, title.kind)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    title.numbers_from = None if again else "admin"
    title.numbers_found = title.numbers_checked_at = None
    said = ("will be looked up again" if again else "it has none" if none
            else " and ".join(str(n) for n in (title.imdb, title.tmdb) if n))
    store.log(s, f"Numbers for {_label(title)}: {said}")
    store.changed(s)
    s.commit()
    return _back(f"/admin/numbers?page={back}" if back else f"/admin/title/{title.id}")


@private.get("")
def overview(request: Request, s: Db):
    sources = dict(s.execute(select(Report.source, func.count()).group_by(Report.source)).all())
    backup = s.scalar(select(func.max(AdminLog.at)).where(AdminLog.action == store.BACKUP))
    late = backup is None or datetime.now(UTC) - backup > timedelta(hours=36)
    return page(
        request, "admin/overview.html", backup=backup, late=late, totals=view.totals(s), sources=sources,
        change=s.get(Change, 1), passkeys=s.scalars(select(Passkey).order_by(Passkey.id)).all(),
        log=s.scalars(select(AdminLog).where(AdminLog.action != store.BACKUP)
                      .order_by(AdminLog.id.desc()).limit(30)).all(),
        imported=s.scalar(select(AdminLog).where(AdminLog.action.startswith(sheet.IMPORT))
                          .order_by(AdminLog.id.desc()).limit(1)),
        unclear=s.scalar(select(func.count()).select_from(Title).where(*UNCLEAR)),
        hidden=s.scalars(select(Title).where(Title.hidden).order_by(Title.key)).all())


@private.post("/import")
def import_sheet(s: Db):
    try:
        result = sheet.read(sheet.download(get_settings().sheet_link))
    except Exception as exc:
        raise HTTPException(502, f"The sheet could not be read: {exc}") from exc
    if not result.entries:
        raise HTTPException(502, "The sheet is empty, so nothing was changed.")
    sheet.save(s, result)
    s.commit()
    return _back("/admin")


@private.post("/remove-sheet")
def remove_sheet(s: Db):
    store.log(s, f"Removed all {sheet.remove(s)} reports from the community sheet")
    s.commit()
    return _back("/admin")


def _year(value: str) -> int | None:
    if not value.strip():
        return None
    if not re.fullmatch(r"(18|19|20)\d\d", value.strip()):
        raise HTTPException(422, f"'{value}' is not a year.")
    return int(value)


def _name(value: str) -> str:
    value = " ".join(value.replace("\0", "").split())
    if not store.key(value) or len(value) > 300:
        raise HTTPException(422, "Please enter a name.")
    return value


def _title(s: Db, title_id: int) -> Title:
    title = s.scalar(select(Title).where(Title.id == title_id).options(
        selectinload(Title.reports).selectinload(Report.copies)))
    if not title:
        raise HTTPException(404)
    return title


def _label(title: Title) -> str:
    return f"{title.name} ({title.year})" if title.year else title.name


@private.get("/add")
def add_form(request: Request):
    return page(request, "admin/edit.html", title=None, ANSWERS=ANSWERS, MEDIA=MEDIA)


@private.post("/add")
def add(s: Db, kind: Annotated[str, Form()], name: Annotated[str, Form()],
        year: Annotated[str, Form()] = ""):
    if kind not in ("movie", "series"):
        raise HTTPException(422, "Choose a movie or a show.")
    title = store.find_or_add(s, kind, _name(name), _year(year))
    store.log(s, f"Added {_label(title)}")
    s.commit()
    return _back(f"/admin/title/{title.id}")


@private.get("/title/{title_id}")
def edit_form(request: Request, s: Db, title_id: int):
    title = _title(s, title_id)
    return page(request, "admin/edit.html", title=title, ANSWERS=ANSWERS, MEDIA=MEDIA,
                verdict=view.verdict_of(title), public=path_of(title))


@private.post("/title/{title_id}")
def edit(s: Db, title_id: int, name: Annotated[str, Form()], year: Annotated[str, Form()] = "",
         hidden: Annotated[bool, Form()] = False):
    title = _title(s, title_id)
    before = _label(title)
    was_hidden = title.hidden
    title = store.correct(s, title, _name(name), _year(year))
    title.hidden = hidden
    if _label(title) != before:
        store.log(s, f"Corrected {before} to {_label(title)}")
    if hidden != was_hidden:
        store.log(s, f"{'Hid' if hidden else 'Showed'} {_label(title)}")
    store.changed(s)
    s.commit()
    return _back(f"/admin/title/{title.id}")


@private.post("/title/{title_id}/report")
def add_report(
    s: Db, title_id: int, answer: Annotated[str, Form()], season: Annotated[str, Form()] = "",
    episodes: Annotated[str, Form()] = "", media: Annotated[str, Form()] = "",
    region: Annotated[str, Form()] = "", delivery: Annotated[str, Form()] = "",
    edition: Annotated[str, Form()] = "", languages: Annotated[str, Form()] = "",
    starts: Annotated[str, Form()] = "", checked: Annotated[bool, Form()] = False,
):
    title = _title(s, title_id)
    new, before = not title.reports, view.verdict_of(title).leaning
    if answer not in ANSWERS or delivery not in ("", *view.DELIVERY):
        raise HTTPException(422, "Please choose an answer from the list.")
    parts: list[tuple[int | None, int | None]] = [(None, None)]
    if title.kind == "series":
        if not re.fullmatch(r"\d{1,4}", season.strip()):
            raise HTTPException(422, "Please enter the season as a number.")
        listed = sheet.numbers(episodes) if episodes.strip() else [None]
        if not listed or len(listed) > 200:
            raise HTTPException(422, "Please enter episodes such as 1-3, 5.")
        parts = [(int(season), n) for n in listed]
    times = sheet.seconds(starts)
    if starts.strip() and not times:
        raise HTTPException(422, "Please enter times such as 0:58:44.")
    facts = {
        "media": [media] if media in MEDIA else [], "regions": [region.strip()[:40]] * bool(region.strip()),
        "delivery": delivery or None, "edition": edition.strip()[:80] or None, "starts": times,
        "languages": [w.strip()[:40] for w in languages.split(",") if w.strip()][:20],
    }
    for number, episode in parts:
        # One vote per title: a second report replaces the first.
        for old in title.reports:
            if (old.source, old.season, old.episode) == ("admin", number, episode):
                s.delete(old)
        s.add(Report(title_id=title.id, season=number, episode=episode, source="admin",
                     answer=answer, copies=[Copy(**facts)] if any(facts.values()) else []))
        if checked:
            _verify(s, title, number, episode, answer)
    store.log(s, f"Reported {ANSWERS[answer].lower()} for {_label(title)}"
              + (f", season {season}" if title.kind == "series" else ""))
    s.flush()
    s.expire(title)
    now = view.verdict_of(_title(s, title_id)).leaning
    what = "added" if new else "verified" if checked else "answer" if before != now else "details"
    store.news(s, title_id, what, before if what == "answer" else None)
    store.changed(s)
    s.commit()
    return _back(f"/admin/title/{title.id}")


def _verify(s: Db, title: Title, season: int | None, episode: int | None, answer: str) -> None:
    for old in title.reports:
        if (old.source, old.season, old.episode) == ("verified", season, episode):
            old.answer = answer
            return
    s.add(Report(title_id=title.id, season=season, episode=episode, source="verified", answer=answer))


@private.post("/title/{title_id}/verify")
def verify(request: Request, s: Db, title_id: int, answer: Annotated[str, Form()] = "",
           season: Annotated[int | None, Form()] = None, episode: Annotated[int | None, Form()] = None,
           all_of_it: Annotated[bool, Form()] = False, undo: Annotated[bool, Form()] = False):
    """Without an answer, what the reports say is right. For a show, `all_of_it` takes in every
    listed episode, or those of one season."""
    title = _title(s, title_id)
    parts: dict[tuple, list[Report]] = {}
    for r in title.reports:
        parts.setdefault((r.season, r.episode), []).append(r)
    chosen = [p for p in parts if p == (season, episode)
              or (all_of_it and (season is None or p[0] == season))]
    if not chosen:
        raise HTTPException(404)
    done = 0
    for part in chosen:
        right = answer or view.about(parts[part]).leaning
        if undo:
            for r in parts[part]:
                if r.source == "verified":
                    s.delete(r)
                    done += 1
        elif right in ANSWERS:
            _verify(s, title, *part, right)
            done += 1
    if not done:
        raise HTTPException(422, "The reports disagree, so please choose which answer is right.")
    if undo:
        s.execute(delete(News).where(News.title_id == title.id, News.what == "verified"))
    else:
        store.news(s, title.id, "verified")
    what = _label(title) + (f", {done} episode{'s' if done > 1 else ''}" if title.kind == "series" else "")
    store.log(s, f"{'No longer verified' if undo else 'Verified'}: {what}")
    store.changed(s)
    s.commit()
    return _back(path_of(title))


@private.post("/report/{report_id}/remove")
def remove_report(s: Db, report_id: int):
    report = s.get(Report, report_id)
    if not report:
        raise HTTPException(404)
    title = report.title
    s.delete(report)
    store.log(s, f"Removed a report about {_label(title)}")
    store.changed(s)
    s.commit()
    return _back(f"/admin/title/{title.id}")
