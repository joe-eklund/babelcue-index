"""IMDb and TMDB numbers. Wikidata itself is never asked here."""

import re

import pytest
from sqlalchemy import select

from app import numbers, sheet, store
from app.models import Title
from tests.conftest import SAMPLE
from tests.test_site import path_of


def item(name, year, imdb, tmdb, main=True, item=None):
    row = {"name": name, "item": item or f"Q{tmdb}", "year": str(year), "imdb": imdb, "tmdb": str(tmdb)}
    return row | ({"main": "1"} if main else {})


@pytest.fixture
def wikidata(monkeypatch):
    """Answers with the rows given for the names in a query."""
    known, asked = [], []

    def ask(query):
        asked.append(query)
        if "DISTINCT ?other" in query:
            return [{"other": "438631"}] if '"tt1160419"' in query else []
        kind = "P4983" if "P4983" in query else "P4947"
        return [r for k, r in known if k == kind and f'"{r["name"]}"@en' in query]

    monkeypatch.setattr(numbers, "ask", ask)
    ask.known, ask.asked = known, asked
    return ask


def everything():
    while numbers.step():
        pass


def get(s, kind, name, year):
    s.expire_all()
    return store.find(s, kind, name, year)


def test_spellings():
    def has(name, wanted):
        return wanted in numbers.spellings(name)

    assert has("Over The Hedge", "Over the Hedge") and has("The WIld Robot", "The Wild Robot")
    assert has("X-Men - The Last Stand", "X-Men: The Last Stand")
    assert has("The Godfather: Part II", "The Godfather Part II") and has("Fast & Furious", "Fast and Furious")
    assert has("Legend - Unrated Version", "Legend") and has("Batman vs Robin", "Batman vs. Robin")


def match(year, tmdb, main=True, sure=True):
    return numbers.Match("x", year, "tt0000001", tmdb, main, sure)


def test_choose():
    a, b, c = match(2021, 1), match(1984, 2), match(2021, 3, main=False)
    assert numbers.choose(2021, [a, b, c]) == a
    assert numbers.choose(2022, [a, b]) == a and numbers.choose(2023, [a, b]) is None
    assert numbers.choose(2021, [c]) == c and numbers.choose(None, [c]) is None
    assert numbers.choose(None, [a, c]) == a and numbers.choose(None, [a, b]) is None
    assert numbers.choose(2021, [a, match(2021, 4)]) is None
    assert numbers.choose(2021, [match(2021, 1, sure=False)]) is None


def test_only_clear_matches_are_saved(data, client, wikidata):
    wikidata.known += [
        ("P4947", item("Dune", 2021, "tt1160419", 438631)), ("P4947", item("Dune", 1984, "tt0087182", 841)),
        ("P4947", item("The Abyss", 1989, "tt0096754", 2756)), ("P4947", item("The Abyss", 1989, "tt9999999", 99)),
        ("P4983", item("Angel", 1999, "tt0162065", 2426))]
    everything()
    dune = get(data, "movie", "Dune", 2021)
    assert (dune.imdb, dune.tmdb, dune.numbers_from) == ("tt1160419", 438631, "wikidata")
    abyss = get(data, "movie", "The Abyss", 1989)
    assert abyss.imdb is None and {m["tmdb"] for m in abyss.numbers_found} == {2756, 99}
    asked = len(wikidata.asked)
    assert numbers.step() == 0 and len(wikidata.asked) == asked  # not again until later

    found = client.get("/api/v1/search?imdb=tt1160419").json()
    assert [(t["name"], t["tmdb"]) for t in found["titles"]] == [("Dune", 438631)]
    assert client.get("/api/v1/search?tmdb=2426&kind=series").json()["count"] == 1
    assert client.get("/api/v1/search?tmdb=2426&kind=movie").json()["count"] == 0
    assert client.get("/api/v1/search?imdb=438631").status_code == 422
    assert "Dune" in client.get("/search?q=tt1160419").text
    text = client.get(path_of(dune)).text
    assert "https://www.imdb.com/title/tt1160419/" in text and "themoviedb.org/movie/438631" in text


def test_an_import_keeps_ids_and_numbers(data, wikidata):
    wikidata.known.append(("P4947", item("Dune", 2021, "tt1160419", 438631)))
    everything()
    before = {t.id: (t.name, t.imdb) for t in data.scalars(select(Title))}
    sheet.save(data, sheet.read(SAMPLE))
    data.commit()
    data.expire_all()
    assert {t.id: (t.name, t.imdb) for t in data.scalars(select(Title))} == before


def test_the_admin_decides(signed_in, data, wikidata):
    wikidata.known.append(("P4947", item("The Abyss", 1989, "tt0096754", 2756)))
    wikidata.known.append(("P4947", item("The Abyss", 1989, "tt9999999", 99)))
    everything()
    abyss = get(data, "movie", "The Abyss", 1989)
    text = signed_in.get("/admin/numbers").text
    assert "The Abyss" in text and "Use this" in text and "Wikidata has nothing" in text
    to = f"/admin/title/{abyss.id}/numbers"
    assert signed_in.post(to, data={"text": "tt0096754 2756", "back": "1"}).headers["location"] == "/admin/numbers?page=1"
    everything()
    abyss = get(data, "movie", "The Abyss", 1989)
    assert (abyss.imdb, abyss.tmdb, abyss.numbers_from) == ("tt0096754", 2756, "admin")
    assert not re.search(rf'id="t{abyss.id}"', signed_in.get("/admin/numbers").text)
    signed_in.post(to, data={"none": "true"})
    everything()
    assert get(data, "movie", "The Abyss", 1989).imdb is None
    signed_in.post(to, data={"again": "true"})
    assert get(data, "movie", "The Abyss", 1989).numbers_from is None

    # One number is enough: Wikidata knows the other.
    dune = get(data, "movie", "Dune", 2021)
    signed_in.post(f"/admin/title/{dune.id}/numbers", data={"text": "https://www.imdb.com/title/tt1160419/?ref_=x"})
    everything()
    assert get(data, "movie", "Dune", 2021).tmdb == 438631
    assert signed_in.post(to, data={"text": "https://www.themoviedb.org/tv/2426-angel"}).status_code == 422
    assert signed_in.post(to, data={"text": "abyss"}).status_code == 422
    signed_in.cookies.clear()
    assert signed_in.get("/admin/numbers").status_code == signed_in.post(to).status_code == 303


def test_a_title_listed_with_and_without_its_year(data, wikidata):
    without = store.find(data, "movie", "Dune", None).id
    wikidata.known.append(("P4947", item("Dune", 2021, "tt1160419", 438631)))
    everything()
    dune = get(data, "movie", "Dune", 2021)
    assert get(data, "movie", "Dune", None).id == dune.id and not data.get(Title, without)
    assert (dune.tmdb, [r.answer for r in dune.reports]) == (438631, ["needed"])


def test_a_remake_is_not_joined(signed_in, data, wikidata):
    wikidata.known += [("P4947", item("Dune", 2021, "tt1160419", 438631)), ("P4947", item("Dune", 1984, "tt0087182", 841))]
    everything()
    assert get(data, "movie", "Dune", 2021).tmdb == 438631 and get(data, "movie", "Dune", None).tmdb is None
    assert "Already listed as" in signed_in.get("/admin/numbers").text


def test_parse():
    assert numbers.parse("https://www.themoviedb.org/movie/438631-dune", "movie") == (None, 438631)
    assert numbers.parse("https://www.imdb.com/title/tt1160419/", "movie") == ("tt1160419", None)
    assert numbers.parse("tt1160419 438631", "movie") == ("tt1160419", 438631)
    assert numbers.parse("438631", "movie") == (None, 438631)


def test_a_new_name_is_looked_up_again(data, wikidata):
    wikidata.known.append(("P4947", item("Dune", 2021, "tt1160419", 438631)))
    everything()
    dune = get(data, "movie", "Dune", 2021)
    store.correct(data, dune, "Dune: Part One", 2021)
    data.commit()
    assert dune.imdb is None and dune.numbers_checked_at is None
