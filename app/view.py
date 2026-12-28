"""What pages and the download show about titles."""

from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.models import Alias, Copy, Report, Title
from app.names import key
from app.verdict import NONE, Verdict, decide

DELIVERY = {"separate": "Separate track", "forced": "Marked as forced",
            "burned_in": "Burned into the picture", "missing": "Missing"}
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
    note: str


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


def verdict_of(title: Title) -> Verdict:
    """A show is as its episodes are: one episode that needs forced subtitles is enough."""
    rules = get_settings()
    if title.kind == "movie":
        return decide((r.answer for r in title.reports), rules)
    parts = defaultdict(list)
    for r in title.reports:
        parts[r.season, r.episode].append(r.answer)
    if not parts:
        return NONE
    order = ["needed", "probably_needed", "optional", "probably_optional", "single", "disagree",
             "probably_not_needed", "not_needed"]
    verdicts = [decide(answers, rules) for answers in parts.values()]
    return min(verdicts, key=lambda v: (order.index(v.code), v.leaning != "needed"))


def languages_of(copies: list[Copy]) -> list[str]:
    return list(dict.fromkeys(name for c in copies for name in c.languages))


def seasons_of(title: Title) -> list[Season]:
    rules = get_settings()
    grouped = defaultdict(lambda: defaultdict(list))
    for r in title.reports:
        if r.season is not None:
            grouped[r.season][r.episode].append(r)
    result = []
    for number, parts in sorted(grouped.items()):
        whole = parts.pop(None, [])
        result.append(Season(
            number, decide((r.answer for r in whole), rules),
            [(n, decide((r.answer for r in rs), rules), rs) for n, rs in sorted(parts.items())],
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
    return Row(title, verdict_of(title), languages_of(copies), note)


def _visible():
    return select(Title).where(~Title.hidden, Title.reports.any()).options(
        selectinload(Title.reports).selectinload(Report.copies))


def search(s: Session, words: str, kind: str | None, page: int = 1) -> tuple[list[Row], int]:
    wanted = key(words)
    query = _visible()
    if kind:
        query = query.where(Title.kind == kind)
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
    count = s.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    query = query.order_by(Title.key, Title.year, Title.id)
    found = s.scalars(query.limit(PAGE).offset((page - 1) * PAGE))
    return [row(t) for t in found], count


def recent(s: Session, count: int = 8) -> list[Row]:
    """Titles with the most to tell: language and scenes are known."""
    told = select(Report.title_id).join(Copy).where(
        func.cardinality(Copy.languages) > 0, func.cardinality(Copy.starts) > 0)
    newest = select(func.max(Report.created_at)).where(Report.title_id == Title.id).scalar_subquery()
    query = _visible().where(Title.id.in_(told), Title.year.is_not(None)).order_by(
        newest.desc(), Title.year.desc(), Title.key)
    return [row(t) for t in s.scalars(query.limit(count))]


def one(s: Session, title_id: int) -> Title | None:
    return s.scalar(_visible().where(Title.id == title_id))


def totals(s: Session) -> dict[str, int]:
    seen = dict(s.execute(select(Title.kind, func.count()).where(
        ~Title.hidden, Title.reports.any()).group_by(Title.kind)).all())
    return {"movies": seen.get("movie", 0), "shows": seen.get("series", 0)}
