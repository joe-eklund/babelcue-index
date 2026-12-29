"""Imports the community sheet. Only facts are taken: its notes are read for languages and
then dropped. Every import replaces all earlier entries from the sheet."""

import io
import re
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import openpyxl
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import store
from app.models import Alias, Copy, Report, Title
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


def download(sheet_link: str) -> bytes:
    with urllib.request.urlopen(f"{sheet_link}/export?format=xlsx", timeout=60) as reply:
        data = reply.read(20_000_001)
    if len(data) > 20_000_000:
        raise ValueError("the sheet is larger than 20 MB")
    return data


def remove(s: Session) -> int:
    """Take out everything that came from the sheet, and titles nothing is left about."""
    count = s.execute(delete(Report).where(Report.source == "sheet")).rowcount
    _tidy(s)
    store.changed(s)
    return count


def _tidy(s: Session) -> None:
    # A corrected or hidden title stays, so the next import finds the correction.
    s.execute(delete(Title).where(
        ~select(Report.id).where(Report.title_id == Title.id).exists(),
        ~select(Alias.id).where(Alias.title_id == Title.id).exists(), ~Title.hidden,
        Title.numbers_from.is_distinct_from("admin")))


IMPORT = "Imported the community sheet"


def _said(s: Session) -> dict[int, tuple[frozenset, frozenset]]:
    """What the sheet says about each title: the answers, and the details about copies."""
    answers, details = defaultdict(set), defaultdict(set)
    for r in s.scalars(select(Report).where(Report.source == "sheet")):
        answers[r.title_id].add((r.season, r.episode, r.answer))
        details[r.title_id] |= {
            (r.season, r.episode, *map(tuple, (c.media, c.regions, c.languages, c.starts)),
             c.delivery, c.edition) for c in r.copies}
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


def save(s: Session, result: Result) -> Counter:
    before = _said(s)
    own = set(s.scalars(select(Report.title_id).where(Report.source != "sheet")))
    names = dict(s.execute(select(Title.id, Title.name)).all())
    s.execute(delete(Report).where(Report.source == "sheet"))
    s.expire_all()
    for e in result.entries:
        title = store.find_or_add(s, e.kind, e.name, e.year)
        for name in e.also:
            store.add_alias(s, title, name)
        s.add(Report(title_id=title.id, season=e.season, episode=e.episode, source="sheet",
                     answer=e.answer, copies=[Copy(**vars(c)) for c in e.copies]))
    s.flush()
    for title in s.scalars(select(Title).where(Title.id.in_(
            select(Report.title_id).where(Report.source == "sheet").group_by(Report.title_id)
            .having(func.count() > 1)), Title.kind == "movie")).all():
        store.one_from_sheet(s, title)
    after = _said(s)
    changes = _compare(s, before, after, own) if before else "the first import"
    gone = sorted(names[i] for i in before.keys() - after.keys() if i in names)
    if gone:
        changes += f", {len(gone)} no longer listed ({', '.join(gone[:10])}{', …' if len(gone) > 10 else ''})"
    s.flush()
    _tidy(s)  # only now, so that a title still in the sheet keeps its id and its numbers
    store.changed(s)
    counts = Counter(e.answer for e in result.entries)
    store.log(s, f"{IMPORT}: {changes}. {len(result.entries)} reports, "
                 f"{len(result.skipped)} rows left out.")
    return counts
