"""After the first import, the admin decides about every change in the sheet, and can correct it."""

import re

import pytest
from sqlalchemy import func, select

from app import sheet, store, view
from app.models import Copy, Report, SheetRow, Title
from tests.conftest import make_sheet

UP = ("BD", "US", "Up (2009)", "0:10:00", "Spanish", "Forced")
GONE = ("BD", "US", "Gone (2012)", "0:01:00", "", "Forced")
LOST = ("BD", "US", "Lost Year", "0:05:00", "Thai", "Separate")
SHOW = ("BD", "US", "Angel (1999)", 3, "Forced", None, "7, 9", None, "", "")


@pytest.fixture
def look(signed_in, s, monkeypatch):
    """Presses the button, with this in the sheet."""
    def look(**tabs):
        monkeypatch.setattr(sheet, "download", lambda link: make_sheet(**tabs))
        reply = signed_in.post("/admin/import")
        assert reply.status_code == 303
        s.expire_all()
        return {c.name: c for c in view.sheet_changes(s)[0]}
    assert look(movies=[UP, GONE, LOST], shows=[SHOW]) == {}  # the first import needs no review
    return look


def decide(client, s, what, *changes):
    assert client.post("/admin/sheet", data={"what": what, "ids": [c.id for c in changes]}).status_code == 303
    s.expire_all()


def form(client, address):
    """The fields of the correction form, as a browser would send them."""
    text = client.get(address).text
    data = {"answer": re.search(r'name="answer".*?value="(\w+)" selected', text, re.S)[1], "media": re.findall(
        r'name="media" value="([^"]+)" checked', text)}
    data["delivery"] = [(re.search(r'value="(\w+)" selected', x) or ["", ""])[1]
                        for x in re.findall(r'name="delivery">(.*?)</select>', text, re.S)]
    for name in ("regions", "edition", "languages", "starts"):
        data[name] = re.findall(rf'name="{name}"[^>]*value="([^"]*)"', text)
    data |= dict(re.findall(r'name="(season|episode)"[^>]*value="([^"]*)"', text))
    return data


def test_nothing_changes_before_the_admin_decides(look, signed_in, s):
    before = [(r.title_id, r.answer) for r in s.scalars(select(Report).order_by(Report.id))]
    changes = look(movies=[UP[:5] + ("Hardcoded",), LOST, ("BD", "US", "New (2020)", "0:04:00", "Thai", "Forced")], shows=[SHOW])
    assert {n: c.what for n, c in changes.items()} == {"Up": "changed", "New": "new", "Gone": "gone"}
    assert (changes["Up"].parts[0].old, changes["Up"].parts[0].new) == (
        ["Needed: US Blu-ray; Subtitle track; Spanish; 0:10:00"],
        ["Needed: US Blu-ray; Burned in; Spanish; 0:10:00"])
    assert before == [(r.title_id, r.answer) for r in s.scalars(select(Report).order_by(Report.id))]
    assert "3 changes are waiting" in signed_in.get("/admin").text and "Remove" in signed_in.get("/admin/sheet").text

    up = store.find(s, "movie", "Up", 2009).id
    decide(signed_in, s, "use", changes["Up"], changes["New"])
    decide(signed_in, s, "ignore", changes["Gone"])
    assert store.find(s, "movie", "Up", 2009).id == up
    assert s.get(Title, up).reports[0].copies[0].delivery == "burned_in"
    assert store.find(s, "movie", "Gone", 2012).reports and store.find(s, "movie", "New", 2020).reports
    assert view.sheet_changes(s) == ([], 0)


def test_an_ignored_change_is_not_offered_again(look, signed_in, s):
    new = dict(movies=[UP, GONE, LOST, ("BD", "US", "New (2020)", "", "", "Forced")], shows=[SHOW])
    decide(signed_in, s, "ignore", look(**new)["New"])
    assert look(**new) == {} and store.find(s, "movie", "New", 2020) is None
    new["movies"][3] = ("BD", "US", "New (2020)", "", "", "Hardcoded")
    changes = look(**new)
    assert changes["New"].what == "new"  # it says something else now
    decide(signed_in, s, "use", changes["New"])
    assert len(store.find(s, "movie", "New", 2020).reports) == 1


def test_the_order_of_rows_is_no_change(look):
    assert look(movies=[LOST, GONE, UP], shows=[SHOW]) == {}
    assert look(movies=[LOST, GONE], shows=[SHOW])["Up"].what == "gone"
    assert look(movies=[LOST, GONE, UP], shows=[SHOW]) == {}  # back before anything was decided


def test_a_removed_title_goes_unless_it_is_verified(look, signed_in, s):
    up = store.find(s, "movie", "Up", 2009).id
    signed_in.post(f"/admin/title/{up}/verify", data={"answer": "needed"})
    changes = look(movies=[LOST], shows=[SHOW])
    assert changes["Up"].verified and not changes["Gone"].verified
    decide(signed_in, s, "use", *changes.values())
    assert store.find(s, "movie", "Gone", 2012) is None
    assert [r.source for r in s.get(Title, up).reports] == ["verified"]
    assert s.scalar(select(func.count(SheetRow.id))) == 2


def test_a_year_that_was_added_keeps_the_title(look, signed_in, s):
    lost = store.find(s, "movie", "Lost Year", None).id
    changes = look(movies=[UP, GONE, LOST[:2] + ("Lost Year (1998)",) + LOST[3:]], shows=[SHOW])
    assert [(c.what, c.parts[0].old, c.parts[0].new) for c in changes.values()] == [("changed", ["Not known"], ["1998"])]
    decide(signed_in, s, "use", *changes.values())
    title = store.find(s, "movie", "Lost Year", 1998)
    assert (title.id, title.year, len(title.reports)) == (lost, 1998, 1)


def test_correct_what_the_sheet_says(look, signed_in, s):
    up = store.find(s, "movie", "Up", 2009)
    report, address = up.reports[0].id, f"/title/{up.id}-up"
    data = form(signed_in, f"/admin/report/{report}")
    assert data == {"answer": "needed", "media": ["0:Blu-ray"], "delivery": ["track", ""], "regions": ["US", ""],
                    "edition": ["", ""], "languages": ["Spanish", ""], "starts": ["0:10:00", ""]}
    data |= {"delivery": ["burned_in", "track"], "media": ["0:Blu-ray", "1:UHD", "1:DVD"], "starts": ["0:12:00", ""]}
    assert signed_in.post(f"/admin/report/{report}", data=data | {"starts": ["soon", ""]}).status_code == 422
    assert signed_in.post(f"/admin/report/{report}", data=data).status_code == 303
    s.expire_all()
    assert [(c.media, c.delivery, c.starts) for c in up.reports[0].copies] == [
        (["Blu-ray"], "burned_in", [720]), (["UHD", "DVD"], "track", [])]
    assert up.reports[0].source == "sheet"
    text = signed_in.get(address).text
    assert "community sheet</a>, corrected here" in text and "0:12:00" in text

    assert look(movies=[UP, GONE, LOST], shows=[SHOW]) == {}  # a correction is not a change in the sheet
    changes = look(movies=[UP[:4] + ("French", "Forced"), GONE, LOST], shows=[SHOW])
    assert changes["Up"].parts[0].mine == [
        "Needed: US Blu-ray; Burned in; Spanish; 0:12:00", "Needed: UHD DVD; Subtitle track"]
    assert changes["Up"].corrected and "<i>Yours</i>" in signed_in.get("/admin/sheet").text
    assert "would replace your correction" in signed_in.get("/admin/sheet").text
    decide(signed_in, s, "ignore", changes["Up"])
    assert up.reports[0].copies[0].starts == [720]

    signed_in.post(f"/admin/report/{report}/undo")
    s.expire_all()
    assert [(c.languages, c.starts) for c in up.reports[0].copies] == [(["French"], [600])]
    assert "corrected here" not in signed_in.get(address).text


def test_correct_an_episode(look, signed_in, s):
    angel = store.find(s, "series", "Angel", 1999)
    report = next(r for r in angel.reports if r.episode == 7).id
    data = form(signed_in, f"/admin/report/{report}")
    assert (data["season"], data["episode"]) == ("3", "7")
    assert signed_in.post(f"/admin/report/{report}", data=data | {"episode": "9"}).status_code == 422
    assert signed_in.post(f"/admin/report/{report}", data=data | {"episode": "8", "checked": "true"}).status_code == 303

    def episodes():
        s.expire_all()
        return sorted((r.episode, r.source) for r in angel.reports)

    assert episodes() == [(8, "sheet"), (8, "verified"), (9, "sheet")]
    # A change to another episode leaves the correction alone.
    changes = look(movies=[UP, GONE, LOST], shows=[SHOW[:6] + ("7, 9, 12",) + SHOW[7:]])
    assert not changes["Angel"].corrected
    decide(signed_in, s, "use", changes["Angel"])
    assert episodes() == [(8, "sheet"), (8, "verified"), (9, "sheet"), (12, "sheet")]
    signed_in.post(f"/admin/report/{report}/undo")
    assert episodes() == [(7, "sheet"), (8, "verified"), (9, "sheet"), (12, "sheet")]


def test_a_removed_report_stays_away(look, signed_in, s):
    up = store.find(s, "movie", "Up", 2009)
    signed_in.post(f"/admin/report/{up.reports[0].id}/remove")
    assert look(movies=[UP, GONE, LOST], shows=[SHOW]) == {}
    s.expire_all()
    assert up.reports == []


def test_the_about_page_shows_the_labels(client):
    text = client.get("/about").text
    for label in ("Needed", "Optional", "Not needed", "People disagree", "Reported as needed", "Probably needed"):
        assert re.search(rf'<span class="label [^"]*"><svg.*?</svg>{label}', text), label
    assert all(re.search(rf'class="icon {kind}"', text) for kind in view.DELIVERY)
    for label in ("Needed", "Optional", "Not needed"):
        assert re.search(rf'</svg>{label} <span class="verified">', text), label


def test_the_kind_of_track_is_stored_but_neither_shown_nor_a_change(look, signed_in, s):
    up = store.find(s, "movie", "Up", 2009)
    assert look(movies=[UP[:5] + ("Separate",), GONE, LOST], shows=[SHOW]) == {}
    address = f"/admin/report/{up.reports[0].id}"
    signed_in.post(address, data=form(signed_in, address) | {"starts": ["0:12:00", ""]})
    s.expire_all()
    assert [(c.delivery, c.way, c.starts) for c in up.reports[0].copies] == [("forced", "track", [720])]
    up.reports[0].copies.append(Copy(media=["Blu-ray"], regions=["US"], delivery="separate",
                                     languages=["Spanish"], starts=[720]))
    s.commit()
    shown = signed_in.get(f"/api/v1/titles/{up.id}").json()["copies"]
    assert [c["subtitles"] for c in shown] == ["track"]  # the two look the same now
