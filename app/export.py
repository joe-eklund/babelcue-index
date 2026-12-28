"""The daily download: everything the Index knows, as one file that is the same for all."""

import gzip
import hashlib
import json
from dataclasses import dataclass
from threading import Lock

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.models import Alias, Change, Report, Title
from app.verdict import decide
from app.view import languages_of

FORMAT = 1


@dataclass(frozen=True)
class File:
    number: int
    etag: str
    plain: bytes
    packed: bytes


_lock = Lock()
_file: File | None = None


def _about(reports: list[Report]) -> dict:
    verdict = decide((r.answer for r in reports), get_settings())
    copies = [c for r in reports for c in r.copies]
    known = [c.delivery for c in copies if c.delivery]
    facts = {
        "verdict": verdict.code, "leaning": verdict.leaning, "reports": verdict.reports,
        "languages": languages_of(copies), "starts": sorted({t for c in copies for t in c.starts}),
        # On how many of the known copies they are part of the picture: nothing is missing there.
        "copies": len(known), "burned_in": known.count("burned_in"),
    }
    return {k: v for k, v in facts.items() if v}


def _title(title: Title, others: list[str]) -> dict:
    facts = {"id": title.id, "kind": title.kind, "name": title.name, "year": title.year,
             "also": others}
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


def build(s: Session, change: Change | None) -> File:
    others: dict[int, list[str]] = {}
    for title_id, name in s.execute(select(Alias.title_id, Alias.key).order_by(Alias.id)):
        others.setdefault(title_id, []).append(name)
    titles = s.scalars(select(Title).where(~Title.hidden, Title.reports.any()).order_by(Title.id)
                       .options(selectinload(Title.reports).selectinload(Report.copies)))
    plain = json.dumps({
        "format": FORMAT,
        "updated": change.at.isoformat(timespec="seconds") if change else None,
        "about": get_settings().origin + "/about",
        "titles": [_title(t, others.get(t.id, [])) for t in titles],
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
