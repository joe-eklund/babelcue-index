"""Imports the community sheet. Only facts are taken: its notes are read for languages and
then dropped. The first import takes over everything. After that, `check` only finds what has changed
in the sheet, and the admin decides about each change (`use` or `ignore`)."""

import http.client
import io
import json
import re
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime

import openpyxl
from sqlalchemy import delete, event, func, select, update
from sqlalchemy.orm import Session, with_loader_criteria

from app import store
from app.config import get_settings
from app.models import Alias, Copy, Report, SheetRow, SheetState, Title, way
from app.names import key, tidy

LANGUAGES = """Afrikaans Albanian Arabic Aramaic Armenian Bengali Bosnian Bulgarian Burmese Cantonese
Catalan Chechen Chinese Croatian Czech Danish Dari Dothraki Dutch Elvish Esperanto Estonian Farsi
Finnish Flemish French Gaelic Georgian German Greek Gujarati Hawaiian Hebrew Hindi Huttese Icelandic
Indonesian Inuit Inuktitut Irish Italian Japanese Khmer Klingon Korean Kryptonian Kurdish Lakota Latin
Latvian Lithuanian Malay Mandarin Maori Mayan Mongolian Navajo Nepali Norwegian Pashto Persian Polish
Portuguese Punjabi Romani Romanian Romulan Russian Samoan Serbian Slovak Somali Spanish Swahili Swedish
Tagalog Tamil Thai Tibetan Trigedasleng Turkish Ukrainian Urdu Uzbek Valyrian Vietnamese Vulcan Welsh
Xhosa Yiddish Zulu""".split()
_LANGUAGE = re.compile(r"\b(" + "|".join(LANGUAGES) + r"|Ukranian|Sign language|ASL)\b", re.I)
_RENAMED = {"Ukranian": "Ukrainian", "Asl": "Sign language", "Farsi": "Persian"}

_MEDIA = {"BD": "Blu-ray", "BR": "Blu-ray", "UHD": "UHD", "DVD": "DVD", "WEB": "Streaming",
          "TV": "TV", "3D": "Blu-ray 3D"}
_REGIONS = {"US": "US", "UK": "UK", "AU": "Australia", "DE": "Germany", "GER": "Germany",
            "JP": "Japan", "JPN": "Japan", "ITA": "Italy", "CAN": "Canada", "ASIA": "Asia",
            "EU": "Europe", "CEE": "Central Europe", "ALL": "All regions"}
_TIME = re.compile(r"(?<!\d)(\d?\d)[:.](\d\d)[:.](\d\d)(?!\d)")
_EPISODE_TIME = re.compile(r"E(\d{1,3})\s*:\s*(\d?\d:\d\d:\d\d)", re.I)
# A row that lists scenes and says that they have no subtitles contradicts itself.
_NOT_SUBTITLED = re.compile(
    r"\b(not|no|without|aren't|isn't)\b[^.]{0,30}\b(sub(title)?s?|subtitled|translat\w*)\b", re.I)
_SUBTITLED = re.compile(r"hard-?\s?(coded|sub)|burn(ed|t)|forced sub\w* (at|on|for|start)", re.I)


@dataclass
class CopyFacts:
    media: list[str] = field(default_factory=list)
    regions: list[str] = field(default_factory=list)
    delivery: str | None = None
    edition: str | None = None
    languages: list[str] = field(default_factory=list)
    starts: list[int] = field(default_factory=list)


@dataclass
class Entry:
    kind: str
    name: str
    year: int | None
    answer: str
    season: int | None = None
    episode: int | None = None
    copies: list[CopyFacts] = field(default_factory=list)
    also: set[str] = field(default_factory=set)  # other names


@dataclass
class Result:
    entries: list[Entry] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # row, why


def _codes(value: str, known: dict[str, str]) -> list[str]:
    parts = re.split(r"[^A-Z0-9]+", value.upper())
    return list(dict.fromkeys(known[p] for p in parts if p in known))


def _delivery(value: str) -> str | None:
    found = {name for word, name in (("hard", "burned_in"), ("sep", "separate"), ("forced", "forced"))
             if word in value.lower()}
    return found.pop() if len(found) == 1 else None


def _languages(text: str) -> list[str]:
    words = (m[1].capitalize() for m in _LANGUAGE.finditer(text))
    return list(dict.fromkeys(_RENAMED.get(w, w) for w in words))


def seconds(text: str) -> list[int]:
    times = (int(h) * 3600 + int(m) * 60 + int(s) for h, m, s in _TIME.findall(text))
    return sorted({t for t in times if t < 6 * 3600})


def numbers(text: str) -> list[int] | None:
    """'1-3, 5 & 8' becomes [1, 2, 3, 5, 8]. None if there is anything else in it."""
    parts = re.findall(r"\d+|[a-z]+\.?|\S", re.sub(r"(\d)\.0\b", r"\1", text.lower()))
    ignored = {"all", "ep", "ep.", "eps", "eps.", "episode", "episodes", "(", ")"}
    parts = [p for p in parts if p not in ignored]
    found: set[int] = set()
    first, to = None, False  # the number before, and whether a range has begun
    for part in parts:
        if part.isdecimal() and len(part) <= 3:
            number = int(part)
            found.update(range(first, number + 1) if to else [number])
            first, to = number, False
        elif part in ("-", "to") and first is not None and not to:
            to = True
        elif part in (",", "&", "and") and first is not None and not to:
            first = None
        else:
            return None
    return None if to or not found or first is None else sorted(found)


def _movie_name(raw: str) -> tuple[str, int | None, str | None, str | None]:
    """Name, year, edition and other name: what is left in brackets is one of the two."""
    name, year = tidy(raw)
    if not (found := re.fullmatch(r"(.+?)\s*\(([^()]*)\)", name)):
        return name, year, None, None
    name, _ = tidy(found[1])
    label = found[2].strip()
    if other := re.fullmatch(r"aka (.+)", label, re.I):
        return name, year, None, tidy(other[1])[0]
    return name, year, label if re.search(r"\w", label) else None, None


def _rows(sheet) -> list[list[str]]:
    rows = sheet.iter_rows(values_only=True)
    next(rows)
    full = ([("" if c is None else str(c).strip()) for c in row] for row in rows)
    return [row + [""] * (12 - len(row)) for row in full]


def _movies(rows: list[list[str]], out: Result) -> None:
    found: dict[tuple[str, int | None], Entry] = {}
    for media, region, raw, time, note, kind, *_ in rows:
        if len(raw) < 2:
            continue
        if kind.lower() in ("none", "n/a") or _NOT_SUBTITLED.search(note):
            out.skipped.append((f"Blu-Rays: {raw}", "unclear whether anything is subtitled"))
            continue
        name, year, edition, other = _movie_name(raw)
        entry = found.setdefault((key(name), year), Entry("movie", name, year, "needed"))
        entry.also.update({other} - {None})
        entry.copies.append(CopyFacts(_codes(media, _MEDIA), _codes(region, _REGIONS),
                                      _delivery(kind), edition, _languages(note),
                                      seconds(time)))
    out.entries += found.values()


def _no_subtitles(rows: list[list[str]], out: Result) -> None:
    found: dict[tuple[str, int | None], Entry] = {}
    for raw, confirmed, note, *_ in rows:
        if len(raw) < 2:
            continue
        if confirmed != "True":
            out.skipped.append((f"No Subtitles: {raw}", "not confirmed"))
        elif _SUBTITLED.search(note):
            out.skipped.append((f"No Subtitles: {raw}", "its comment mentions subtitles"))
        else:
            name, year, _, other = _movie_name(raw)
            entry = found.setdefault((key(name), year), Entry("movie", name, year, "not_needed"))
            entry.also.update({other} - {None})
    out.entries += found.values()


def _shows(rows: list[list[str]], out: Result) -> None:
    found: dict[tuple, Entry] = {}
    for media, region, raw, seasons, kind, _track, episodes, _, note, start, *_ in rows:
        if len(raw) < 2:
            continue
        name, year = tidy(re.sub(r"\(HBO Mini-Series\)", "", raw))
        by_season = {int(n): numbers(eps) or [None] for n, eps in
                     re.findall(r"Season (\d+):\s*([\d, &-]+)", episodes)}
        if not by_season:
            listed = numbers(seasons.split("\n")[0])
            if not listed:
                out.skipped.append((f"TV Shows: {raw}", f"no season number: '{seasons[:40]}'"))
                continue
            # Which season the episodes belong to is only clear if there is one.
            eps = (numbers(episodes) if len(listed) == 1 else None) or [None]
            by_season = {season: eps for season in listed}
        times = defaultdict(list)
        for episode, time in _EPISODE_TIME.findall(start):
            times[int(episode)] += seconds(time)
        for season, eps in by_season.items():
            for episode in eps:
                entry = found.setdefault((key(name), year, season, episode), Entry(
                    "series", name, year, "needed", season, episode))
                entry.copies.append(CopyFacts(
                    _codes(media, _MEDIA), _codes(region, _REGIONS), _delivery(kind), None,
                    # With several episodes, the note does not say which language is in which.
                    _languages(note) if len(eps) == 1 else [], times.get(episode, [])))
    out.entries += found.values()


def _add_years(entries: list[Entry]) -> list[Entry]:
    """Give a title without a year the year of its namesake, if only one can be meant and it
    says the same. Otherwise it may be a remake, and stays without."""
    dated = defaultdict(set)
    for e in entries:
        if e.year:
            dated[e.kind, key(e.name)].add((e.year, e.answer))
    merged: dict[tuple, Entry] = {}
    for e in sorted(entries, key=lambda e: e.year is None):
        same = dated[e.kind, key(e.name)]
        if e.year is None and len(same) == 1:
            year, answer = next(iter(same))
            if answer == e.answer:
                e.year = year
        full = (e.kind, key(e.name), e.year, e.season, e.episode, e.answer)
        if full in merged:
            merged[full].copies += e.copies
            merged[full].also |= e.also
        else:
            merged[full] = e
    return list(merged.values())


def read(data: bytes) -> Result:
    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = Result()
    _movies(_rows(book["Blu-Rays"]), out)
    _no_subtitles(_rows(book["No Subtitles"]), out)
    _shows(_rows(book["TV Shows"]), out)
    out.entries = _add_years(out.entries)
    return out


class Trouble(Exception):
    """Why the sheet can't be used, in words for the admin. Nothing was changed."""

    def __init__(self, problem: str, lasting: bool = True):
        super().__init__(problem)
        self.lasting = lasting


def download(sheet_link: str) -> bytes:
    try:
        with urllib.request.urlopen(f"{sheet_link}/export?format=xlsx", timeout=30) as reply:
            data = reply.read(20_000_001)
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 410):
            raise Trouble("There is no sheet at its address anymore.") from exc
        if exc.code in (401, 403):
            raise Trouble("The sheet is not public anymore.") from exc
        raise Trouble(f"Google answered with an error ({exc.code}).", lasting=False) from exc
    except (OSError, http.client.HTTPException) as exc:
        raise Trouble("Google could not be reached.", lasting=False) from exc
    if len(data) > 20_000_000:
        raise Trouble("The sheet is larger than 20 MB.")
    if not data.startswith(b"PK"):  # a page to sign in, for example
        raise Trouble("Google sent a web page instead of the sheet. It may not be public anymore.")
    return data


def fetch(s: Session, data: bytes | None = None) -> Result:
    """Reads the sheet, or this copy of it. Raises Trouble if it is of no use."""
    if data is None:
        data = download(get_settings().sheet_link)
    try:
        result = read(data)
    except Exception as exc:  # whatever openpyxl makes of it
        raise Trouble("The sheet is not built as before, so it could not be read.") from exc
    if not result.entries:
        raise Trouble("The sheet is empty.")
    _expect_most(s, result)
    return result


def _expect_most(s: Session, result: Result) -> None:
    """A tab that was emptied is not a long list of titles to remove."""
    def group(kind: str, said: dict) -> str:
        if kind == "series":
            return "shows"
        needed = any(p["answer"] == "needed" for p in said["parts"])
        return "movies with forced subtitles" if needed else "movies without forced subtitles"

    names = {full[:2] for full in _packed(result)}
    known, missing = Counter(), Counter()
    for row in s.scalars(select(SheetRow).where(SheetRow.said.is_not(None))):
        name = group(row.kind, row.said)
        known[name] += 1
        missing[name] += (row.kind, row.key) not in names
    for name, count in missing.items():
        if count > 20 and count > known[name] / 4:
            raise Trouble(f"{count:,} of the {known[name]:,} {name} are missing from the sheet.")


def state(s: Session) -> SheetState:
    return s.get(SheetState, 1) or SheetState(id=1, lasting=False, retired=False, hidden=False)


def failed(s: Session, trouble: Trouble) -> None:
    now = state(s)
    now.problem, now.lasting, now.at = str(trouble), trouble.lasting, datetime.now(UTC)
    s.add(now)
    store.log(s, f"The community sheet could not be used: {trouble}")


def works(s: Session) -> None:
    s.execute(update(SheetState).values(problem=None, retired=False))


def retire(s: Session) -> None:
    """The website keeps what the sheet said, and no longer links to it."""
    now = state(s)
    if now.problem and not now.retired:
        now.retired = True
        store.log(s, "Marked the community sheet as no longer online")


def hide(s: Session, hidden: bool) -> None:
    now = state(s)
    if now.hidden != hidden:
        now.hidden = hidden
        s.add(now)
        store.log(s, "Hid the sheet's data" if hidden else "Showed the sheet's data again")
        store.changed(s)


# Set in Session.info for everything visitors see (app/web.py). Then nothing that such a session reads
# has reports from the sheet in it, whichever query asks: pages, counts, search, API and download.
WITHOUT = "without the sheet"


@event.listens_for(Session, "do_orm_execute")
def _leave_out(query) -> None:
    if query.session.info.get(WITHOUT) and query.is_select and not query.is_column_load \
            and not query.is_relationship_load:
        query.statement = query.statement.options(
            with_loader_criteria(Report, Report.source != "sheet", include_aliases=True))


def shown(s: Session) -> bool:
    """Whether anything that this session can read is from the sheet."""
    return s.scalar(select(Report.id).where(Report.source == "sheet").limit(1)) is not None


def remove(s: Session) -> int:
    """Take out everything that came from the sheet, and titles nothing is left about."""
    ids = set(s.scalars(select(Report.title_id).where(Report.source == "sheet")))
    count = s.execute(delete(Report).where(Report.source == "sheet")).rowcount
    s.execute(delete(SheetRow))
    _tidy(s, ids)
    store.changed(s)
    return count


def _tidy(s: Session, ids: set[int]) -> None:
    # A corrected or hidden title stays, and so does its other name.
    s.execute(delete(Title).where(
        Title.id.in_(ids), ~select(Report.id).where(Report.title_id == Title.id).exists(),
        ~select(Alias.id).where(Alias.title_id == Title.id).exists(), ~Title.hidden,
        Title.numbers_from.is_distinct_from("admin")))


IMPORT = "Imported the community sheet"
CHECK = "Compared with the community sheet"
PENDING = SheetRow.said.is_distinct_from(SheetRow.found)


def _packed(result: Result) -> dict[tuple, dict]:
    """What the sheet says, by title."""
    found: dict[tuple, dict] = {}
    for e in result.entries:
        said = found.setdefault((e.kind, key(e.name), e.year),
                                {"name": e.name, "year": e.year, "also": [], "parts": []})
        said["also"] = sorted({*said["also"], *e.also})
        said["parts"].append({"season": e.season, "episode": e.episode, "answer": e.answer,
                              "copies": [vars(c) for c in e.copies]})
    return found


def parts_of(said: dict | None) -> dict[tuple, list[dict]]:
    """By season and episode. For a movie, there is one part without either."""
    parts = defaultdict(list)
    for p in said["parts"] if said else []:
        parts[p["season"], p["episode"]].append(p)
    return parts


def _plain(parts: list[dict]) -> list:
    """What matters for a comparison: not the order of the rows, nor which kind of track it is."""
    return sorted([p["answer"], sorted(json.dumps(c | {"delivery": way(c["delivery"])}, sort_keys=True)
                                       for c in p["copies"])] for p in parts)


def changed_parts(old: dict | None, new: dict | None) -> list[tuple]:
    a, b = parts_of(old), parts_of(new)
    return sorted((p for p in a.keys() | b.keys() if _plain(a.get(p, [])) != _plain(b.get(p, []))),
                  key=lambda p: [-1 if n is None else n for n in p])


def _same(old: dict | None, new: dict | None) -> bool:
    if old is None or new is None:
        return old is new
    return (old["year"], old["also"]) == (new["year"], new["also"]) and not changed_parts(old, new)


def check(s: Session, result: Result) -> int:
    """Notes what the sheet says now, and changes nothing else. Returns how many titles differ."""
    rows = {(r.kind, r.key, r.year): r for r in s.scalars(select(SheetRow))}
    found = _packed(result)
    # A year that was added or put right: still the same title.
    gone, new = defaultdict(list), defaultdict(list)
    for full in rows.keys() - found.keys():
        gone[full[:2]].append(full)
    for full in found.keys() - rows.keys():
        new[full[:2]].append(full)
    for name in gone.keys() & new.keys():
        if len(gone[name]) == len(new[name]) == 1:
            (old,), (now,) = gone[name], new[name]
            if None in (old[2], now[2]) or abs(old[2] - now[2]) == 1:
                rows[now] = rows.pop(old)
                rows[now].year = now[2]
    for full, said in found.items():
        if not (row := rows.get(full)):
            row = SheetRow(kind=full[0], key=full[1], year=full[2])
            s.add(row)
        row.found = row.said if _same(row.said, said) else said
    for full in rows.keys() - found.keys():
        rows[full].found = None
        if rows[full].said is None:
            s.delete(rows[full])
    s.flush()
    return s.scalar(select(func.count()).select_from(SheetRow).where(PENDING))


def is_first(s: Session) -> bool:
    return s.scalar(select(SheetRow.id).where(SheetRow.said.is_not(None)).limit(1)) is None


def ignore(s: Session, ids: list[int]) -> int:
    """Keep what is shown. The same change is not offered again."""
    rows = s.scalars(select(SheetRow).where(SheetRow.id.in_(ids), PENDING)).all()
    for row in rows:
        row.said = row.found
        if row.said is None:
            s.delete(row)
    s.flush()
    return len(rows)


def use(s: Session, ids: list[int] | None = None) -> str:
    """Take over what the sheet says now, for these rows or for all. Returns what that changed."""
    first = is_first(s)
    rows = s.scalars(select(SheetRow).where(PENDING, *([] if ids is None else [SheetRow.id.in_(ids)]))
                     .order_by(SheetRow.id)).all()
    for row in rows:
        title = s.get(Title, row.title_id) if row.title_id else None
        if row.found:
            title = title or store.find_or_add(s, row.kind, row.found["name"], row.year)
            if row.said and title.year == row.said["year"] != row.found["year"]:
                title = store.correct(s, title, title.name, row.found["year"])
            for name in row.found["also"]:
                store.add_alias(s, title, name)
            row.title_id = title.id
            s.flush()
    todo = defaultdict(set)
    for row in rows:
        if row.title_id:
            todo[row.title_id].update(changed_parts(row.said, row.found))
    names = dict(s.execute(select(Title.id, Title.name).where(Title.id.in_(todo))).all())
    own = set(s.scalars(select(Report.title_id).where(Report.source != "sheet", Report.title_id.in_(todo))))
    before = _said(s, todo)
    for row in rows:
        row.said = row.found
        if row.said is None:
            s.delete(row)
    s.flush()
    _rebuild(s, todo)
    after = _said(s, todo)
    changes = "the first import" if first else _compare(s, before, after, own)
    if gone := sorted(names[i] for i in before.keys() - after.keys()):
        changes += f", {len(gone)} no longer listed ({', '.join(gone[:10])}{', …' if len(gone) > 10 else ''})"
    _tidy(s, set(todo))
    store.changed(s)
    return changes


def save(s: Session, result: Result) -> Counter:
    """Take over the whole sheet without a review: for the first import."""
    check(s, result)
    changes = use(s)
    store.log(s, f"{IMPORT}: {changes}. {len(result.entries)} reports, "
                 f"{len(result.skipped)} rows left out.")
    return Counter(e.answer for e in result.entries)


def part_of(report: Report) -> tuple[int | None, int | None]:
    """Where the sheet lists this, also if the admin has corrected the episode."""
    where = report.corrected_from or {"season": report.season, "episode": report.episode}
    return where["season"], where["episode"]


def _rebuild(s: Session, todo: dict[int, set[tuple]]) -> None:
    """Make the reports from the sheet again, for these parts of these titles."""
    for r in s.scalars(select(Report).where(Report.source == "sheet", Report.title_id.in_(todo))).all():
        if part_of(r) in todo[r.title_id]:
            s.delete(r)
    s.flush()
    s.expire_all()
    for row in s.scalars(select(SheetRow).where(SheetRow.title_id.in_(todo)).order_by(SheetRow.id)).all():
        for part, listed in parts_of(row.said).items():
            if part in todo[row.title_id]:
                s.add_all(Report(title_id=row.title_id, season=part[0], episode=part[1], source="sheet",
                                 answer=p["answer"], copies=[Copy(**c) for c in p["copies"]]) for p in listed)
    s.flush()
    for title in s.scalars(select(Title).where(Title.id.in_(
            select(Report.title_id).where(Report.source == "sheet", Report.title_id.in_(todo))
            .group_by(Report.title_id).having(func.count() > 1)), Title.kind == "movie")).all():
        store.one_from_sheet(s, title)
    s.flush()


def undo_correction(s: Session, report: Report) -> bool:
    """Back to what the sheet says. False if it no longer says anything about this."""
    part = part_of(report)
    rows = s.scalars(select(SheetRow).where(SheetRow.title_id == report.title_id))
    if not any(part in parts_of(row.said) for row in rows):
        return False
    _rebuild(s, {report.title_id: {part}})
    store.changed(s)
    return True


def _said(s: Session, ids) -> dict[int, tuple[frozenset, frozenset]]:
    """What is shown from the sheet about each title: the answers, and the details about copies."""
    answers, details = defaultdict(set), defaultdict(set)
    for r in s.scalars(select(Report).where(Report.source == "sheet", Report.title_id.in_(ids))):
        answers[r.title_id].add((r.season, r.episode, r.answer))
        details[r.title_id] |= {
            (r.season, r.episode, *map(tuple, (c.media, c.regions, c.languages, c.starts)),
             c.way, c.edition) for c in r.copies}
    return {i: (frozenset(a), frozenset(details[i])) for i, a in answers.items()}


def _compare(s: Session, before: dict, after: dict, own: set[int]) -> str:
    """Notes what is new, and sums it up for the admin."""
    count = Counter()
    for i, (answers, details) in after.items():
        if i not in before:
            store.news(s, i, "details" if i in own else "added")
            count["new"] += 1
        elif (answers, details) != before[i]:
            old = {a for *_, a in before[i][0]}
            if len(old) == 1 and old != {a for *_, a in answers}:
                store.news(s, i, "answer", *old)
            else:
                store.news(s, i, "details")
            count["updated"] += 1
    return f"{count['new']} new, {count['updated']} updated"
