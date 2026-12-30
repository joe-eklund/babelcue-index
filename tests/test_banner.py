"""The announcement at the top of every page."""

from datetime import UTC, datetime, timedelta

from app import banner
from app.models import AdminLog, Banner


def test_announcement(signed_in, s):
    assert 'class="banner"' not in signed_in.get("/").text
    form = {"text": " Offline on <b>Sunday</b> ", "link": "/about", "hours": "24"}
    for wrong in ({"text": " "}, {"text": "x" * 301}, {"link": "javascript:alert(1)"}, {"link": "//evil.example"},
                  {"link": "http://example.com"}, {"hours": "5"}):
        assert signed_in.post("/admin/banner", data=form | wrong).status_code == 422, wrong
    assert signed_in.post("/admin/banner", data=form).status_code == 303
    for address in ("/", "/privacy", "/admin", "/nope"):
        text = signed_in.get(address).text
        assert "Offline on &lt;b&gt;Sunday&lt;/b&gt;" in text and '<a href="/about">Read more</a>' in text, address
    signed_in.post("/admin/banner", data={"text": "Something else"})  # replaces it
    assert "Something else" in signed_in.get("/").text and s.query(Banner).count() == 1
    assert signed_in.post("/admin/banner/remove").status_code == 303
    assert 'class="banner"' not in signed_in.get("/").text
    assert [x.action for x in s.query(AdminLog).order_by(AdminLog.id)][-1] == "Took the announcement down"


def test_an_announcement_ends_by_itself(client, s):
    s.add(Banner(id=1, text="Over", until=datetime.now(UTC) - timedelta(minutes=1)))
    s.commit()
    assert "Over" not in client.get("/").text
    s.get(Banner, 1).until = datetime.now(UTC) + timedelta(minutes=1)
    s.commit()
    banner.forget()
    assert "Over" in client.get("/").text


def test_only_the_admin_can_announce(client, s):
    client.headers["origin"] = str(client.base_url).rstrip("/")
    assert client.post("/admin/banner", data={"text": "Hello"}).headers["location"] == "/admin/sign-in"
    assert s.query(Banner).count() == 0
