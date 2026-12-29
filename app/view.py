"""What pages and the download show about titles."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import UTC, date
from threading import Lock

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app import sheet
from app.config import get_settings
from app.models import Alias, Change, Copy, News, Report, SheetRow, Title, way
from app.names import key
from app.verdict import ANSWERS, NONE, Verdict, decide

DELIVERY = {"track": "Subtitle track", "burned_in": "Burned in", "missing": "Missing"}
STATUS = ANSWERS | {"disagree": "People disagree"}
PAGE = 50


def clock(seconds: int) -> str:
    return f"{seconds // 3600}:{seconds % 3600 // 60:02}:{seconds % 60:02}"


def listing(words: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(words[:-1]), *words[-1:]]))


@dataclass
class Row:
    title: Title
    verdict: Verdict
    languages: list[str]
    deliveries: list[str]
    note: str


@dataclass(frozen=True)
class Facts:
    """What a title can be filtered by."""

    kind: str
    status: str
    verified: bool
    deliveries: frozenset[str]
    year: int | None
    imdb: str | None
    tmdb: int | None


@dataclass(frozen=True)
class Filters:
    kind: str = ""
    status: tuple[str, ...] = ()
    delivery: tuple[str, ...] = ()
    verified: bool = False
    year: int | None = None
    imdb: str | None = None
    tmdb: int | None = None

    def allow(self, f: Facts, but: str = "") -> bool:
        """Whether a title fits. `but` names one filter to leave out."""
        return ((self.year is None or f.year == self.year)
                and (self.imdb is None or f.imdb == self.imdb)
                and (self.tmdb is None or f.tmdb == self.tmdb)
                and (but == "kind" or not self.kind or f.kind == self.kind)
                and (but == "status" or not self.status or f.status in self.status)
                and (but == "delivery" or not self.delivery or not f.deliveries.isdisjoint(self.delivery))
                and (but == "verified" or not self.verified or f.verified))


@dataclass
class Found:
    rows: list[Row]
    count: int
    # How many there are for each choice, given the other filters.
    choices: dict[str, Counter] = field(default_factory=dict)


@dataclass
class Season:
    number: int
    whole: Verdict  # from reports about the season without episodes
    episodes: list[tuple[int, Verdict, list[Report]]]
    reports: list[Report]

    @property
    def summary(self) -> str:
        needed = sum(v.leaning == "needed" for _, v, _ in self.episodes)
        if needed:
            return f"{needed} episode{'s' if needed > 1 else ''} listed"
        return "Episodes not listed"


def about(reports: list[Report]) -> Verdict:
    """The verdict on one movie, episode or season."""
    verified = next((r.answer for r in reports if r.source == "verified"), None)
    return decide((r.answer for r in reports if r.source != "verified"), get_settings(), verified)


def verdict_of(title: Title) -> Verdict:
    """A show is as its episodes are: one episode that needs forced subtitles is enough."""
    if title.kind == "movie":
        return about(title.reports)
    parts = defaultdict(list)
    for r in title.reports:
        parts[r.season, r.episode].append(r)
    if not parts:
        return NONE
    order = ["needed", "probably_needed", "optional", "probably_optional", "single", "disagree",
             "probably_not_needed", "not_needed"]
    verdicts = [about(reports) for reports in parts.values()]
    first = min(verdicts, key=lambda v: (order.index(v.code), v.leaning != "needed"))
    # A show is only verified once everything listed about it is.
    return replace(first, verified=all(v.verified for v in verdicts))


def deliveries_of(copies: list[Copy]) -> list[str]:
    known = {c.way for c in copies}
    return [d for d in DELIVERY if d in known]


def distinct(copies: list[Copy]) -> list[Copy]:
    """Without those that look the same as another one."""
    return list({(*map(tuple, (c.media, c.regions, c.languages, c.starts)), c.way, c.edition): c
                 for c in reversed(copies)}.values())[::-1]


def languages_of(copies: list[Copy]) -> list[str]:
    return list(dict.fromkeys(name for c in copies for name in c.languages))


def seasons_of(title: Title) -> list[Season]:
    grouped = defaultdict(lambda: defaultdict(list))
    for r in title.reports:
        if r.season is not None:
            grouped[r.season][r.episode].append(r)
    result = []
    for number, parts in sorted(grouped.items()):
        whole = parts.pop(None, [])
        result.append(Season(
            number, about(whole),
            [(n, about(rs), rs) for n, rs in sorted(parts.items())],
            whole + [r for rs in parts.values() for r in rs]))
    return result


def row(title: Title) -> Row:
    copies = [c for r in title.reports for c in r.copies]
    if title.kind == "series":
        seasons = sorted({r.season for r in title.reports if r.season is not None})
        note = f"Season{'s' if len(seasons) > 1 else ''} {listing([str(n) for n in seasons])}"
        note = note if seasons else ""
    elif starts := sorted({t for c in copies for t in c.starts}):
        note = f"First at {clock(starts[0])}"
    else:
        note = "Scenes not marked yet" if any(r.answer != "not_needed" for r in title.reports) else ""
    return Row(title, verdict_of(title), languages_of(copies), deliveries_of(copies), note)


def _visible():
    return select(Title).where(~Title.hidden, Title.reports.any()).options(
        selectinload(Title.reports).selectinload(Report.copies))


_lock = Lock()
_facts: tuple[int, dict[int, Facts]] | None = None


def facts(s: Session) -> dict[int, Facts]:
    """For every title shown. Verdicts are not stored, so this is worked out again after a change."""
    global _facts
    change = s.get(Change, 1)
    number = change.number if change else 0
    with _lock:
        if _facts is None or _facts[0] != number:
            found = {}
            for title in s.scalars(_visible()):
                verdict = verdict_of(title)
                copies = [c for r in title.reports for c in r.copies]
                found[title.id] = Facts(title.kind, verdict.leaning or "disagree", verdict.verified,
                                        frozenset(deliveries_of(copies)), title.year,
                                        title.imdb, title.tmdb)
            _facts = number, found
        return _facts[1]


def search(s: Session, words: str = "", filters: Filters = Filters(), page: int = 1) -> Found:  # noqa: B008
    words = words.strip()
    if re.fullmatch(r"tt\d{7,9}", words):
        words, filters = "", replace(filters, imdb=words)
    wanted = key(words)
    query = select(Title.id)
    if wanted:
        # A year at the end, as in "dune 2021", may be part of the name or not.
        name, _, last = wanted.rpartition(" ")
        year = int(last) if name and last.isdigit() and len(last) == 4 else None
        other = select(Alias.title_id).where(Alias.key.contains(wanted, autoescape=True))
        matches = [Title.key.contains(wanted, autoescape=True), Title.id.in_(other)]
        if len(wanted) > 3:
            # Also with typing slips. The first part is what the index can answer.
            near = name if year else wanted
            alike = Title.key.op("%")(near) & (func.similarity(Title.key, near) > 0.45)
            matches.append(alike & (Title.year == year) if year else alike)
        if year:
            matches.append(Title.key.contains(name, autoescape=True) & (Title.year == year))
        query = query.where(or_(*matches)).order_by(
            (Title.key == wanted).desc(), Title.key.startswith(wanted, autoescape=True).desc(),
            func.similarity(Title.key, wanted).desc())
    known = facts(s)
    matching = [(i, known[i]) for i in s.scalars(query.order_by(Title.key, Title.year, Title.id))
                if i in known]
    ids = [i for i, f in matching if filters.allow(f)]
    choices = {
        "kind": Counter(f.kind for _, f in matching if filters.allow(f, "kind")),
        "status": Counter(f.status for _, f in matching if filters.allow(f, "status")),
        "delivery": Counter(d for _, f in matching if filters.allow(f, "delivery") for d in f.deliveries),
        "verified": Counter(f.verified for _, f in matching if filters.allow(f, "verified")),
    }
    shown = ids[(page - 1) * PAGE : page * PAGE]
    titles = {t.id: t for t in s.scalars(_visible().where(Title.id.in_(shown)))}
    return Found([row(titles[i]) for i in shown if i in titles], len(ids), choices)


def recent(s: Session, count: int = 8) -> list[Row]:
    """Titles with the most to tell: language and scenes are known."""
    told = select(Report.title_id).join(Copy).where(
        func.cardinality(Copy.languages) > 0, func.cardinality(Copy.starts) > 0)
    newest = select(func.max(Report.created_at)).where(Report.title_id == Title.id).scalar_subquery()
    query = _visible().where(Title.id.in_(told), Title.year.is_not(None)).order_by(
        newest.desc(), Title.year.desc(), Title.key)
    return [row(t) for t in s.scalars(query.limit(count))]


def news(s: Session, page: int = 1, count: int = PAGE) -> tuple[list[tuple[date, list[Row]]], int]:
    """What was added or updated, by day, and how many entries there are."""
    listed = select(News).join(Title).where(~Title.hidden, Title.reports.any())
    total = s.scalar(select(func.count()).select_from(listed.subquery()))
    days: dict[date, list[Row]] = {}
    for entry in s.scalars(listed.order_by(News.at.desc(), Title.key, News.id).offset((page - 1) * count)
                           .limit(count).options(selectinload(News.title).selectinload(Title.reports)
                                                 .selectinload(Report.copies))):
        shown = row(entry.title)
        old = f"Was {ANSWERS[entry.before].lower()} before" if entry.before else "New status"
        shown.note = {"added": "Added", "answer": old, "details": "New details",
                      "verified": "Now verified"}[entry.what]
        days.setdefault(entry.at.astimezone(UTC).date(), []).append(shown)
    return list(days.items()), total


def one(s: Session, title_id: int) -> Title | None:
    return s.scalar(_visible().where(Title.id == title_id))


def totals(s: Session) -> dict[str, int]:
    seen = dict(s.execute(select(Title.kind, func.count()).where(
        ~Title.hidden, Title.reports.any()).group_by(Title.kind)).all())
    return {"movies": seen.get("movie", 0), "shows": seen.get("series", 0)}


@dataclass
class PartChange:
    name: str
    old: list[str]
    new: list[str]
    mine: list[str] = field(default_factory=list)  # what the admin corrected it to


@dataclass
class SheetChange:
    """A difference between the sheet and what the admin last used or ignored."""

    id: int
    what: str  # changed, new or gone
    kind: str
    name: str
    year: int | None
    title: Title | None
    parts: list[PartChange]
    more: int
    corrected: bool
    verified: bool


def _in_words(parts: list[dict]) -> list[str]:
    lines = []
    for p in parts:
        for c in p["copies"] or [{}]:
            facts = [" ".join([*c.get("regions", []), *c.get("media", [])]), c.get("edition"),
                     DELIVERY.get(way(c.get("delivery"))), ", ".join(c.get("languages", [])),
                     " ".join(clock(t) for t in c.get("starts", []))]
            lines.append(f"{ANSWERS[p['answer']]}: {'; '.join(filter(None, facts)) or 'no details'}")
    return lines


def _corrected(reports: list[Report], part: tuple) -> list[str]:
    lines = []
    for r in reports:
        if r.corrected_from and sheet.part_of(r) == part:
            if (r.season, r.episode) != part:
                lines.append(_part_name(r.season, r.episode))
            lines += _in_words([{"answer": r.answer, "copies": [
                {k: getattr(c, k) for k in ("regions", "media", "edition", "delivery", "languages", "starts")}
                for c in r.copies]}])
    return lines


def _part_name(season: int | None, episode: int | None) -> str:
    return ("" if season is None else f"Season {season}" if episode is None
            else f"Season {season}, episode {episode}")


def sheet_changes(s: Session, count: int = 100) -> tuple[list[SheetChange], int]:
    order = case((SheetRow.found.is_(None), 2), (SheetRow.title_id.is_(None), 1), else_=0)
    total = s.scalar(select(func.count()).select_from(SheetRow).where(sheet.PENDING))
    rows = s.scalars(select(SheetRow).where(sheet.PENDING).order_by(order, SheetRow.key, SheetRow.year)
                     .limit(count)).all()
    titles = {t.id: t for t in s.scalars(select(Title).where(Title.id.in_({r.title_id for r in rows}))
                                         .options(selectinload(Title.reports)))}
    changes = []
    for r in rows:
        title = titles.get(r.title_id)
        what = "gone" if r.found is None else "changed" if title else "new"
        # Without a title, an earlier version of this was ignored: there is nothing to compare with.
        old, new = r.said if what != "new" else None, r.found
        parts = sheet.changed_parts(old, new)
        a, b = sheet.parts_of(old), sheet.parts_of(new)
        mine = title.reports if title else []
        listed = [PartChange(_part_name(*part), _in_words(a.get(part, [])), _in_words(b.get(part, [])),
                             _corrected(mine, part)) for part in parts[:12]]
        if old and new and old["year"] != new["year"]:
            years = [[str(x["year"] or "Not known")] for x in (old, new)]
            listed.insert(0, PartChange("Year", *years))
        if old and new and old["also"] != new["also"]:
            listed.insert(0, PartChange("Other names", old["also"], new["also"]))
        changes.append(SheetChange(
            r.id, what, r.kind, title.name if title else (new or old)["name"], r.year, title, listed,
            max(0, len(parts) - 12),
            any(x.corrected_from and sheet.part_of(x) in parts for x in mine),
            any(x.source == "verified" and (x.season, x.episode) in parts for x in mine)))
    return changes, total


def examples() -> dict[str, Verdict]:
    """The labels as they look on every page, for the page that explains them."""
    rules = get_settings()
    return {answer: decide([answer] * 100, rules) for answer in ANSWERS} | {
        "disagree": decide(["needed", "not_needed"] * 50, rules), "single": decide(["needed"], rules),
        "probably": Verdict("probably_needed", "Probably needed", 2, "needed"),
        "verified": [decide([answer], rules, answer) for answer in ("needed", "optional", "not_needed")]}
