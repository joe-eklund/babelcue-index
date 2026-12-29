from sqlalchemy import func, select

from app import sheet, store, view
from app.config import Settings
from app.limits import Limit, caller
from app.models import Report, Title
from app.names import key, tidy
from app.verdict import decide
from tests.conftest import SAMPLE, make_sheet


def test_names():
    assert tidy("Abyss, The (1989)") == ("The Abyss", 1989)
    assert tidy("Hobbit, The: An Unexpected Journey (2012)") == ("The Hobbit: An Unexpected Journey", 2012)
    assert tidy("A-Team, The (2010") == ("The A-Team", 2010)
    assert tidy("2012 (2009)") == ("2012", 2009)
    assert key("Amélie & the Dog’s") == key("AMELIE and the dogs")


def test_episode_lists():
    assert sheet.numbers("1-3, 5 & 8") == [1, 2, 3, 5, 8]
    assert sheet.numbers("4.0") == [4]
    assert sheet.numbers("1-8 (all)") == list(range(1, 9))
    assert sheet.numbers("Eps. 2 to 4 and 7") == [2, 3, 4, 7] and sheet.numbers("1 2") == [1, 2]
    for text in ("Various, too many", "", "3-", "-3", "1,,2", "2,", "1-2-", "1234", "All 6.", "1" + " " * 50_000 + "x"):
        assert sheet.numbers(text) is None


def test_verdicts():
    def label(*counts):
        answers = ["needed"] * counts[0] + ["not_needed"] * counts[1]
        return decide(answers, Settings()).label

    assert label(0, 0) == "No reports yet"
    assert label(1, 0) == "Reported as needed"
    assert label(0, 1) == "Reported as not needed"
    assert label(2, 0) == "Probably needed"
    assert label(1, 1) == label(2, 1) == "People disagree"
    assert label(1, 3) == "Probably not needed"
    assert label(5, 0) == label(5, 1) == "Needed"
    assert label(4, 1) == "Needed"
    assert label(5, 2) == "People disagree"


def test_sheet_takes_facts_only():
    result = sheet.read(SAMPLE)
    movies = {(e.name, e.year): e for e in result.entries if e.kind == "movie"}
    abyss = movies["The Abyss", 1989]
    assert [(c.media, c.regions, c.delivery, c.edition, c.languages, c.starts) for c in abyss.copies] == [
        (["Blu-ray"], ["US"], "burned_in", None, ["Russian"], [4345]),
        (["UHD"], ["UK"], "separate", "Extended Cut", ["Russian"], [190, 3600]),
    ]
    assert "secret plot" not in repr(result.entries)
    assert movies["Bastille Day", 2016].also == {"The Take"}
    assert movies["12 Angry Men", 1957].answer == "not_needed"
    # The same name with a year says the same, so it is the same one.
    assert ("Taken Away", None) not in movies and len(movies["Taken Away", 2008].copies) == 2
    # Dune without a year says the opposite of Dune (2021): it may be the older one.
    assert movies["Dune", None].answer == "not_needed" and movies["Dune", 2021].answer == "needed"
    shows = {(e.name, e.season, e.episode): e for e in result.entries if e.kind == "series"}
    assert set(shows) == {("The 100", 1, None), ("The 100", 2, None), ("Angel", 3, 7), ("Angel", 3, 12)}
    assert shows["Angel", 3, 7].copies[0].starts == [926]
    assert shows["Angel", 3, 7].copies[0].languages == []  # which episode is not said
    assert {row.split(": ")[1] for row, _ in result.skipped} == {
        "Silent (2001)", "Unsure (1999)", "Odd (2000)", "Lost Season"}


def test_import_again_keeps_corrections_and_own_reports(data):
    s = data
    count = s.scalar(select(func.count(Title.id)))
    title = store.find(s, "movie", "Dune", None)
    s.add(Report(title_id=title.id, source="admin", answer="not_needed"))
    store.correct(s, title, "Dune", 1984)
    store.correct(s, store.find(s, "movie", "Taken Away", 2008), "Taken Far Away", 2008)
    hidden = store.find(s, "movie", "12 Angry Men", 1957)
    hidden.hidden = True
    s.commit()
    sheet.save(s, sheet.read(SAMPLE))
    s.commit()
    assert s.scalar(select(func.count(Title.id))) == count
    title = store.find(s, "movie", "Dune", 1984)
    assert store.find(s, "movie", "Dune", None).id == title.id
    assert view.verdict_of(title).label == "Probably not needed"
    assert [t.name for t in s.scalars(select(Title).where(Title.name.like("Taken%")))] == ["Taken Far Away"]
    assert view.search(s, "12 angry men").count == 0
    sheet.remove(s)
    s.commit()
    assert s.scalar(select(func.count(Report.id))) == 1


def test_the_tab_about_scenes_wins(s):
    sheet.save(s, sheet.read(make_sheet(
        movies=[("BD", "US", "Geostorm (2017)", "0:10:00", "Hindi", "Hardcoded")],
        none=[("Geostorm (2017)", True, None), ("Up (2009)", True, None), ("Up", True, None)])))
    s.commit()
    assert [(t.name, view.verdict_of(t).label, t.reports[0].copies != []) for t in s.scalars(select(Title).order_by(Title.name))] == [
        ("Geostorm", "Reported as needed", True), ("Up", "Reported as not needed", False)]


def test_correcting_to_an_existing_title_joins_them(data):
    s = data
    title = store.correct(s, store.find(s, "movie", "Dune", None), "Dune", 2021)
    s.commit()
    s.expire_all()
    # Both are from the sheet, and what it says about the scene wins.
    assert view.verdict_of(title).label == "Reported as needed" and len(title.reports) == 1
    sheet.save(s, sheet.read(SAMPLE))
    s.commit()
    s.expire_all()
    assert view.verdict_of(title).label == "Reported as needed" and len(title.reports) == 1
    assert store.find(s, "movie", "Dune", None).id == title.id


def test_search(data):
    def names(words, kind=None):
        return [(r.title.name, r.title.year) for r in view.search(data, words, view.Filters(kind or "")).rows]

    assert names("abyss") == names("The Abys") == names("ABYSS, 1989") == [("The Abyss", 1989)]
    assert names("dune 2021") == [("Dune", 2021)]
    assert names("the take") == [("Bastille Day", 2016)]  # its other name
    assert names("angel", "movie") == [] and names("angel", "series") == [("Angel", 1999)]
    assert names("%") == names("") and names("100%_") == [("The 100", None)]


def test_limit():
    limit = Limit(3, 60)
    assert [limit.wait("a", 0) for _ in range(4)] == [0, 0, 0, 21]
    assert limit.wait("b", 0) == 0
    assert limit.wait("a", 21) == 0 and limit.wait("a", 21) > 0
    assert limit.wait("a", 500) == 0
    limit.forget(510)
    assert list(limit._free_at) == ["a"]
    limit.forget(521)
    assert not limit._free_at
    assert caller("2001:db8::1") == caller("2001:db8::ffff") != caller("2001:db8:0:1::1")
    assert caller("203.0.113.7") == "203.0.113.7"


def test_verified_decides(data):
    s = data
    dune = store.find(s, "movie", "Dune", 2021)
    s.add_all([Report(title_id=dune.id, source="verified", answer="not_needed")])
    s.commit()
    s.expire_all()
    verdict = view.verdict_of(dune)
    assert (verdict.label, verdict.verified, verdict.reports) == ("Not needed", True, 1)
    sheet.save(s, sheet.read(SAMPLE))  # another import does not undo it
    s.commit()
    s.expire_all()
    assert view.verdict_of(store.find(s, "movie", "Dune", 2021)).verified


def test_filters(data):
    def names(**filters):
        return {r.title.name for r in view.search(data, "", view.Filters(**filters)).rows}

    assert names(status=("not_needed",)) == {"12 Angry Men", "Dune"}
    assert names(delivery=("burned_in",)) == {"The Abyss", "The 100"}
    assert names(delivery=("burned_in",), kind="movie") == {"The Abyss"}
    assert names(delivery=("burned_in", "track")) == {
        "The Abyss", "The 100", "Dune", "Bastille Day", "Angel", "Taken Away"}
    assert names(delivery=("burned_in",), status=("not_needed",)) == set() == names(verified=True)
    found = view.search(data, "abyss", view.Filters(delivery=("missing",)))
    # The numbers say what each choice would show, whatever is picked in the same group.
    assert found.count == 0 and found.choices["delivery"] == {"burned_in": 1, "track": 1}
