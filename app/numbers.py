"""IMDb and TMDB numbers of titles.

They come from Wikidata, whose data is free to share (CC0). The website looks titles up in the
background, a few at a time. Only a clear match is saved: the rest waits for the admin, whose
choice is never changed from here.
"""

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from threading import Event

from sqlalchemy import or_, select

from app import db, store
from app.config import get_settings
from app.models import Title

log = logging.getLogger(__name__)
ADDRESS = "https://query.wikidata.org/sparql"
BATCH = 50
PAUSE, IDLE = 10, 600  # seconds between batches, and until the next look when there is nothing to do
AGAIN = timedelta(days=30)  # Wikidata may know by then what it does not know today
# Wikidata's properties for the TMDB number and for dates. Having the right kind of TMDB number
# also shows that something is a movie or a show, and not an episode or a song.
PROPERTIES = {"movie": ("P4947", "wdt:P577"), "series": ("P4983", "(wdt:P580|wdt:P577)")}

_SMALL = {"a", "an", "the", "and", "or", "of", "in", "on", "at", "to", "for", "from", "with", "by", "as",
          "into"}
_EDITION = re.compile(r"[\s:(\[-]+(Unrated|Uncensored|Extended|Theatrical|Director'?s|Remastered)"
                      r"(\s+(Version|Cut|Edition))?[)\]]?$", re.IGNORECASE)


@dataclass(frozen=True)
class Match:
    name: str
    year: int | None
    imdb: str | None
    tmdb: int | None
    main_name: bool  # and not only another name for it
    sure: bool = True  # False if Wikidata has several numbers for it


def spellings(name: str) -> set[str]:
    """Wikidata only finds exact names, so this gives the usual ways to write one."""
    names = {name, _EDITION.sub("", name), name.removeprefix("Marvel's ")}
    names |= {re.sub(r"\s*-\s+", ": ", n) for n in names}
    names |= {re.sub(r"[:,]? (Part|Vol)\b", rf"{mark} \1", n) for n in names for mark in ("", ":", ",")}
    names |= {n.replace(" & ", " and ") for n in names} | {n.replace(" and ", " & ") for n in names}
    names |= {n.replace(" vs ", " vs. ") for n in names}
    return {n for n in names | {_capitals(n) for n in names} if n}


def _capitals(name: str) -> str:
    """'Over The Hedge' becomes 'Over the Hedge', and 'The WIld Robot' 'The Wild Robot'."""
    words = name.split(" ")
    for i, word in enumerate(words):
        first = i == 0 or words[i - 1].endswith(":")
        if word.lower() in _SMALL and not first:
            words[i] = word.lower()
        elif re.fullmatch(r"[A-Z]{2}[a-z]+", word):
            words[i] = word.capitalize()
        else:
            words[i] = word[:1].upper() + word[1:]
    return " ".join(words)


def ask(query: str) -> list[dict[str, str]]:
    request = urllib.request.Request(
        ADDRESS, urllib.parse.urlencode({"query": query, "format": "json"}).encode(),
        {"User-Agent": get_settings().wikidata_user_agent, "Accept": "application/sparql-results+json"})
    with urllib.request.urlopen(request, timeout=30) as reply:
        rows = json.load(reply)["results"]["bindings"]
    return [{name: cell["value"] for name, cell in row.items()} for row in rows]


def look_up(kind: str, names: list[str]) -> dict[str, list[Match]]:
    """What Wikidata has under each of these names."""
    tmdb, dates = PROPERTIES[kind]
    asked = {name: spellings(name) for name in names}
    values = " ".join(f"{json.dumps(n, ensure_ascii=False)}@{language}"
                      for n in sorted(set().union(*asked.values())) for language in ("en", "mul"))
    # In the order written: names first. Else Wikidata may start with all the movies there are.
    rows = ask(f"""SELECT ?name ?item ?main (MIN(YEAR(?date)) AS ?year)
        (GROUP_CONCAT(DISTINCT ?i) AS ?imdb) (GROUP_CONCAT(DISTINCT ?t) AS ?tmdb) WHERE {{
        hint:Query hint:optimizer "None" .
        VALUES ?name {{ {values} }} ?item rdfs:label|skos:altLabel ?name . ?item wdt:{tmdb} ?t .
        OPTIONAL {{ ?item wdt:P345 ?i }} OPTIONAL {{ ?item {dates} ?date }}
        OPTIONAL {{ ?item rdfs:label ?name BIND(1 AS ?main) }} }} GROUP BY ?name ?item ?main""")
    found = {}
    for name, ways in asked.items():
        items: dict[str, Match] = {}
        for row in rows:
            known = items.get(row["item"])
            if row["name"] in ways and (known is None or not known.main_name):
                imdb = re.findall(r"\btt\d+\b", row.get("imdb", ""))
                numbers = re.findall(r"\b\d+\b", row["tmdb"])
                if numbers:
                    items[row["item"]] = Match(
                        row["name"], int(row["year"]) if row.get("year") else None,
                        imdb[0] if imdb else None, int(numbers[0]), "main" in row,
                        len(imdb) < 2 and len(numbers) < 2)
        found[name] = sorted(items.values(), key=lambda m: (not m.main_name, -(m.year or 0), m.tmdb))
    return found


def choose(year: int | None, matches: list[Match]) -> Match | None:
    """The one that is meant, if that is clear."""
    if year:
        # Countries can differ by a year in when something came out.
        matches = ([m for m in matches if m.year == year]
                   or [m for m in matches if m.year and abs(m.year - year) == 1])
        matches = [m for m in matches if m.main_name] or matches
    else:  # then only a name that nothing else has will do
        matches = [m for m in matches if m.main_name]
    return matches[0] if len(matches) == 1 and matches[0].sure else None


def step(size: int = BATCH) -> int:
    """Looks up the next titles. Returns how many: 0 if there was nothing to do."""
    return _complete() or _match(size)


def _match(size: int) -> int:
    waiting = select(Title).where(
        Title.numbers_from.is_(None), ~Title.hidden, Title.reports.any(),
        or_(Title.numbers_checked_at.is_(None), Title.numbers_checked_at < datetime.now(UTC) - AGAIN))
    with db.session() as s:
        first = s.scalar(waiting.order_by(Title.numbers_checked_at.nulls_first(), Title.id).limit(1))
        if not first:
            return 0
        titles = s.scalars(waiting.where(Title.kind == first.kind).limit(size).order_by(
            Title.numbers_checked_at.nulls_first(), Title.id)).all()
    found = look_up(first.kind, [t.name for t in titles])
    with db.session() as s:
        changed = False
        for old in titles:
            title = s.get(Title, old.id, with_for_update=True)
            # The admin may have been faster.
            if not title or title.numbers_from or (title.name, title.year) != (old.name, old.year):
                continue
            matches = found[title.name]
            right = choose(title.year, matches)
            title.numbers_checked_at = datetime.now(UTC)
            other = right and s.scalar(select(Title).where(
                Title.kind == title.kind, Title.tmdb == right.tmdb, Title.id != title.id).limit(1))
            if other and title.key == other.key and (title.year is None) != (other.year is None):
                # Listed with and without its year. Only the name would not be enough: it may be a remake.
                dated, other = (title, other) if title.year else (other, title)
                title = store.correct(s, other, dated.name, dated.year)
                store.log(s, f"Joined two entries for {title.name} ({title.year})")
                changed = True
            elif other:
                right = None  # two titles cannot be the same one
            if right:
                title.imdb, title.tmdb, title.numbers_from = right.imdb, right.tmdb, "wikidata"
                title.numbers_found = None
                changed = True
                s.flush()
            else:
                title.numbers_found = [asdict(m) for m in matches[:8]]
        if changed:
            store.changed(s)
        s.commit()
    return len(titles)


def _complete() -> int:
    """If the admin gave one of the two numbers, Wikidata often knows the other."""
    with db.session() as s:
        title = s.scalar(select(Title).where(
            Title.numbers_from == "admin", Title.numbers_checked_at.is_(None),
            Title.imdb.is_(None) != Title.tmdb.is_(None)).order_by(Title.id).limit(1))
    if not title:
        return 0
    tmdb = PROPERTIES[title.kind][0]
    known, wanted = (("P345", tmdb) if title.imdb else (tmdb, "P345"))
    rows = ask(f'SELECT DISTINCT ?other WHERE {{ ?item wdt:{known} "{title.imdb or title.tmdb}" ; '
               f"wdt:{wanted} ?other }}")
    others = [r["other"] for r in rows if re.fullmatch(r"tt\d+" if title.tmdb else r"\d+", r["other"])]
    with db.session() as s:
        now = s.get(Title, title.id, with_for_update=True)
        if now and (now.imdb, now.tmdb, now.numbers_from) == (title.imdb, title.tmdb, "admin"):
            now.numbers_checked_at = datetime.now(UTC)
            if len(others) == 1:
                if title.imdb:
                    now.tmdb = int(others[0])
                else:
                    now.imdb = others[0]
                store.changed(s)
            s.commit()
    return 1


def parse(text: str, kind: str) -> tuple[str | None, int | None]:
    """From links to IMDb and TMDB, or the plain numbers. Raises ValueError with what is wrong."""
    imdb = re.search(r"\btt\d{7,9}\b", text)
    link = re.search(r"themoviedb\.org/(movie|tv)/(\d{1,9})", text)
    if link and link[1] != ("movie" if kind == "movie" else "tv"):
        raise ValueError(f"This link is for a {'TV show' if link[1] == 'tv' else 'movie'}.")
    plain = re.search(r"(?<![\w/.-])\d{1,9}(?![\w/.-])", text)
    tmdb = int(link[2]) if link else int(plain[0]) if plain else None
    if not imdb and not tmdb:
        raise ValueError("Please paste a link to IMDb or TMDB, or a number such as tt1160419.")
    return imdb[0] if imdb else None, tmdb


def run(stop: Event) -> None:
    """In a thread of the website, for as long as it runs."""
    wait, size = PAUSE, BATCH
    while not stop.wait(wait):
        try:
            wait, size = (PAUSE if step(size) else IDLE), BATCH
        except Exception as exc:
            # Fewer next time, in case it was too much at once.
            wait, size = IDLE, max(1, size // 4)
            if isinstance(exc, urllib.error.HTTPError) and exc.headers.get("Retry-After", "").isdigit():
                wait = max(IDLE, min(int(exc.headers["Retry-After"]), 86400))
            log.warning("Wikidata could not be asked (%s); trying again in %d s", exc, wait)


def run_once() -> int:
    """Everything that waits, for the command on the server."""
    total = 0
    while done := step():
        total += done
        time.sleep(2)
    return total
