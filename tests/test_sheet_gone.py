"""The website works without the community sheet, and says what is wrong with it."""

import io
import urllib.error
import urllib.request

import pytest
from sqlalchemy import func, select

from app import sheet, store
from app.models import Report, SheetRow
from app.web import path_of
from tests.conftest import SAMPLE, make_sheet

FAILURES = {
    "deleted": (404, "no sheet at its address", True),
    "private": (401, "not public", True),
    "down": (503, "Google answered with an error (503)", False),
    "offline": (urllib.error.URLError("no route"), "could not be reached", False),
    "slow": (TimeoutError(), "could not be reached", False),
    "sign-in page": (b"<!doctype html>", "sent a web page", True),
    "other tabs": (b"PK but not a workbook", "not built as before", True),
    "empty": (make_sheet(), "The sheet is empty", True),
}


@pytest.fixture
def google(monkeypatch):
    def answers(what):
        def urlopen(address, timeout):
            if isinstance(what, int):
                raise urllib.error.HTTPError(address, what, "", {}, None)
            if isinstance(what, Exception):
                raise what
            return io.BytesIO(what)
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return answers


def press(client):
    reply = client.post("/admin/import")
    assert reply.status_code == 303
    return client.get("/admin").text


@pytest.mark.parametrize("name", FAILURES)
def test_a_failed_check_changes_nothing(name, google, signed_in, data):
    what, words, lasting = FAILURES[name]
    count = data.scalar(select(func.count(Report.id)))
    google(what)
    text = press(signed_in)
    assert words in text and "Nothing was changed" in text
    assert ("The sheet is gone</button>" in text) == lasting == ("try again later" not in text)
    assert data.scalar(select(func.count(Report.id))) == count
    assert data.scalar(select(func.count(SheetRow.id)).where(sheet.PENDING)) == 0
    google(SAMPLE)
    assert "did not work" not in press(signed_in)


def test_gone_for_good_and_back(google, signed_in, data):
    page = path_of(store.find(data, "movie", "Dune", 2021))
    link = "docs.google.com"
    signed_in.post("/admin/retire-sheet")  # nothing is wrong, so there is nothing to say
    assert link in signed_in.get(page).text and link in signed_in.get("/about").text
    google(404)
    press(signed_in)
    assert link in signed_in.get(page).text  # only the admin decides that it is gone
    assert signed_in.post("/admin/retire-sheet").status_code == 303
    for address in (page, "/about"):
        text = signed_in.get(address).text
        assert link not in text and "no longer online" in text, address
    assert "no longer online" in press(signed_in)  # another try does not forget it
    google(SAMPLE)
    press(signed_in)
    assert link in signed_in.get(page).text and link in signed_in.get("/about").text


def test_an_emptied_tab_is_not_a_list_of_changes(google, signed_in, s):
    movies = [("BD", "US", f"Movie {n} (2001)", "", "", "Forced") for n in range(60)]
    none = [(f"Quiet {n} (2001)", True, "") for n in range(30)]
    google(make_sheet(movies=movies, none=none))
    press(signed_in)
    google(make_sheet(movies=movies))
    assert "30 of the 30 movies without forced subtitles are missing" in press(signed_in)
    assert s.scalar(select(func.count(SheetRow.id)).where(sheet.PENDING)) == 0
    google(make_sheet(movies=movies[:50], none=none))  # so many can really be gone
    assert "10 changes are waiting" in press(signed_in)
