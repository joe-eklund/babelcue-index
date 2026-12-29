"""Changes to the data. Everything that writes goes through here."""

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import AdminLog, Alias, Change, Copy, News, Report, SheetRow, Title
from app.names import key


def changed(s: Session) -> None:
    now = func.now()
    s.execute(insert(Change).values(id=1, number=1, at=now).on_conflict_do_update(
        index_elements=["id"], set_={"number": Change.number + 1, "at": now}))


def log(s: Session, action: str) -> None:
    s.add(AdminLog(action=action))


def news(s: Session, title_id: int, what: str, before: str | None = None) -> None:
    """Several changes to a title within a day are shown as one."""
    last = s.scalar(select(News).where(
        News.title_id == title_id, News.at > func.now() - text("interval '1 day'")).order_by(News.id.desc()))
    if not last:
        s.add(News(title_id=title_id, what=what, before=before))
        return
    last.at = func.now()
    if last.what != "added" and not (what == "details" and last.what != "details"):
        last.what, last.before = what, before


BACKUP = "Saved a backup"


def find(s: Session, kind: str, name: str, year: int | None) -> Title | None:
    """The title with this name, or the one that a title of this name was corrected to."""
    for table, column in ((Title, Title.id), (Alias, Alias.title_id)):
        found = s.scalar(select(column).where(
            table.kind == kind, table.key == key(name), table.year.is_not_distinct_from(year)))
        if found:
            return s.get(Title, found)
    return None


def find_or_add(s: Session, kind: str, name: str, year: int | None) -> Title:
    if not (title := find(s, kind, name, year)):
        title = Title(kind=kind, name=name, year=year, key=key(name))
        s.add(title)
        s.flush()
    return title


def add_alias(s: Session, title: Title, name: str) -> None:
    """Another name of a title. A title that really has this name keeps it."""
    if not find(s, title.kind, name, title.year):
        s.add(Alias(kind=title.kind, key=key(name), year=title.year, title_id=title.id))
        s.flush()


def one_from_sheet(s: Session, title: Title) -> None:
    """The sheet counts as one report about a movie. Its tab "No Subtitles" is about discs without
    forced subtitles, so what it lists on its other tab, with the scene or the language, wins."""
    if title.kind != "movie":
        return
    first, *others = s.scalars(
        select(Report).where(Report.title_id == title.id, Report.source == "sheet").order_by(
            Report.corrected_from.is_(None), Report.answer != "needed", Report.id)).all() or [None]
    for report in others:
        if report.answer == first.answer:
            s.execute(update(Copy).where(Copy.report_id == report.id).values(report_id=first.id))
        s.expire(report)
        s.delete(report)
    s.flush()
    s.expire(title)


def correct(s: Session, title: Title, name: str, year: int | None) -> Title:
    """Rename a title. If the right one exists already, the two become one."""
    old = (title.kind, title.key, title.year)
    new_key = key(name)
    if (title.key, title.year) == (new_key, year):
        title.name = name
        return title
    other = s.scalar(select(Title).where(
        Title.kind == title.kind, Title.key == new_key, Title.year.is_not_distinct_from(year),
        Title.id != title.id))
    if other:
        for table in (Report, Alias, SheetRow):
            s.execute(update(table).where(table.title_id == title.id).values(title_id=other.id))
        if title.numbers_from and not other.numbers_from:
            other.imdb, other.tmdb, other.numbers_from = title.imdb, title.tmdb, title.numbers_from
        s.expire(title)
        s.delete(title)
        s.flush()
        title = other
        one_from_sheet(s, title)
    else:
        title.name, title.key, title.year = name, new_key, year
        if title.numbers_from != "admin":  # they were found under the old name
            title.imdb = title.tmdb = title.numbers_from = title.numbers_found = None
            title.numbers_checked_at = None
    s.execute(insert(Alias).values(kind=old[0], key=old[1], year=old[2], title_id=title.id)
              .on_conflict_do_update(constraint="alias_once", set_={"title_id": title.id}))
    s.flush()
    return title
