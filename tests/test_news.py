from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app import sheet, store, view
from app.models import AdminLog, News
from tests.conftest import make_sheet

OLD = [("BD", "US", "Up (2009)", "0:10:00", "Spanish", "Forced"), ("BD", "US", "Gone (2012)", "0:01:00", "", "Forced"),
       ("BD", "US", "Same (2001)", "0:02:00", "French", "Separate")]
SHOW = [("BD", "US", "Angel (1999)", 3, "Forced", None, "7", None, "Italian", "")]


def load(s, **tabs):
    sheet.save(s, sheet.read(make_sheet(**tabs)))
    s.commit()
    s.expire_all()


def shown(s):
    return {r.title.name: r.note for _, rows in view.news(s)[0] for r in rows}


def age(s):
    s.query(News).update({"at": datetime.now(UTC) - timedelta(days=3)})
    s.commit()


def test_an_import_shows_what_changed(s, client):
    load(s, movies=OLD, none=[("Heat (1995)", True, None)], shows=SHOW)
    assert shown(s) == {} and "Nothing has changed" in client.get("/recent").text
    assert "Recent movies" in client.get("/").text
    load(s, movies=OLD, none=[("Heat (1995)", True, None)], shows=SHOW)
    assert shown(s) == {}  # the same again is no news

    load(s, movies=[OLD[0][:5] + ("Hardcoded",), OLD[2], ("BD", "US", "Heat (1995)", "0:03:00", "Spanish", "Forced"),
                    ("BD", "US", "Fresh (2020)", "0:04:00", "Thai", "Forced")],
         shows=[*SHOW, ("BD", "US", "Angel (1999)", 3, "Forced", None, "9", None, "Italian", "")])
    assert shown(s) == {"Up": "New details", "Heat": "Was not needed before", "Fresh": "Added", "Angel": "New details"}
    said = s.scalar(select(AdminLog.action).order_by(AdminLog.id.desc()).limit(1))
    assert "1 new, 3 updated, 1 no longer listed (Gone)" in said
    text = client.get("/recent").text
    assert "Fresh" in text and "Same" not in text and datetime.now(UTC).strftime("%B %-d, %Y") in text
    assert "Recently added and updated" in client.get("/").text

    store.find(s, "movie", "Fresh", 2020).hidden = True
    s.commit()
    assert "Fresh" not in client.get("/recent").text


def test_own_reports_are_news(signed_in, s):
    load(s, movies=OLD)
    up = store.find(s, "movie", "Up", 2009)
    signed_in.post(f"/admin/title/{up.id}/report", data={"answer": "needed", "delivery": "burned_in"})
    assert shown(s) == {"Up": "New details"}
    signed_in.post(f"/admin/title/{up.id}/verify", data={"answer": "needed"})
    s.expire_all()
    assert shown(s) == {"Up": "Now verified"}  # one entry a day
    signed_in.post(f"/admin/title/{up.id}/verify", data={"undo": "true"})
    s.expire_all()
    assert shown(s) == {}
    signed_in.post("/admin/add", data={"kind": "movie", "name": "Mine", "year": "2020"})
    mine = store.find(s, "movie", "Mine", 2020)
    signed_in.post(f"/admin/title/{mine.id}/report", data={"answer": "needed", "checked": "true"})
    s.expire_all()
    assert shown(s) == {"Mine": "Added"}
    age(s)
    signed_in.post(f"/admin/title/{mine.id}/verify", data={"answer": "optional"})
    s.expire_all()
    assert [r.note for _, rows in view.news(s)[0] for r in rows] == ["Now verified", "Added"]
    assert "Last import" in signed_in.get("/admin").text
