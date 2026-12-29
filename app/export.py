"""What the API says about titles, and the daily download: all of them in one file, the same for all.

The /api page (app/templates/api.html) describes every field. Others build on them: add fields,
but do not change or remove any without a new version of the address.
"""

import gzip
import hashlib
import json
from dataclasses import dataclass
from threading import Lock

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.models import Alias, Change, Copy, Report, Title
from app.view import about, distinct, languages_of

FORMAT = 1


@dataclass(frozen=True)
class File:
    number: int
    etag: str
    plain: bytes
    packed: bytes


_lock = Lock()
_file: File | None = None


def _copy(copy: Copy) -> dict:
    facts = {"media": copy.media, "regions": copy.regions, "edition": copy.edition,
             "subtitles": copy.way, "languages": copy.languages, "starts": copy.starts}
    return {k: v for k, v in facts.items() if v}


def _about(reports: list[Report]) -> dict:
    verdict = about(reports)
    copies = distinct([c for r in reports for c in r.copies])
    facts = {
        "verdict": verdict.code, "leaning": verdict.leaning, "reports": verdict.reports,
        "verified": verdict.verified, "languages": languages_of(copies),
        "starts": sorted({t for c in copies for t in c.starts}), "copies": [_copy(c) for c in copies],
    }
    return {k: v for k, v in facts.items() if v}


def entry(title: Title, others: list[str]) -> dict:
    facts = {"id": title.id, "kind": title.kind, "name": title.name, "year": title.year,
             "imdb": title.imdb, "tmdb": title.tmdb, "also": others}
    facts = {k: v for k, v in facts.items() if v is not None and v != []}
    if title.kind == "movie":
        return facts | _about(title.reports)
    parts: dict[tuple, list[Report]] = {}
    for r in title.reports:
        parts.setdefault((r.season, r.episode), []).append(r)
    ordered = sorted(parts.items(), key=lambda p: [-1 if n is None else n for n in p[0]])
    return facts | {"parts": [
        {k: v for k, v in (("season", season), ("episode", episode)) if v is not None}
        | _about(reports) for (season, episode), reports in ordered]}


def other_names(s: Session, ids: list[int] | None = None) -> dict[int, list[str]]:
    query = select(Alias.title_id, Alias.key).order_by(Alias.id)
    others: dict[int, list[str]] = {}
    for title_id, name in s.execute(query if ids is None else query.where(Alias.title_id.in_(ids))):
        others.setdefault(title_id, []).append(name)
    return others


def build(s: Session, change: Change | None) -> File:
    others = other_names(s)
    titles = s.scalars(select(Title).where(~Title.hidden, Title.reports.any()).order_by(Title.id)
                       .options(selectinload(Title.reports).selectinload(Report.copies)))
    plain = json.dumps({
        "format": FORMAT,
        "updated": change.at.isoformat(timespec="seconds") if change else None,
        "about": get_settings().origin + "/about",
        "titles": [entry(t, others.get(t.id, [])) for t in titles],
    }, ensure_ascii=False, separators=(",", ":")).encode()
    return File(change.number if change else 0, hashlib.sha256(plain).hexdigest()[:32], plain,
                gzip.compress(plain, 6, mtime=0))


def current(s: Session) -> File:
    """Built again only after something changed, also if an import in another process did it."""
    global _file
    change = s.get(Change, 1)
    number = change.number if change else 0
    with _lock:
        if _file is None or _file.number != number:
            _file = build(s, change)
        return _file
