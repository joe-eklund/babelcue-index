"""What's new, and the announcement at the top of every page."""

from datetime import UTC, date, datetime, timedelta
from xml.etree import ElementTree

import pytest

from app import banner, posts
from app.models import AdminLog, Banner


@pytest.fixture
def two_posts(monkeypatch):
    listed = [posts.read("draft-later", "# Not yet\n\nSoon."),
              posts.read("2027-01-05-online", "# Online & <new>\n\nSee [the API](/api).\n\n## More\n\n<script>alert(1)</script>")]
    monkeypatch.setattr(posts, "every", lambda: listed)


def test_every_post_can_be_read():
    assert len(posts.every()) == len(list(posts.FOLDER.glob("*.md"))) > 0
    for name, text in (("online", "# Title"), ("2027-01-05-online", "No title"), ("2027-13-05-online", "# Title")):
        with pytest.raises(ValueError):
            posts.read(name, text)


def test_a_draft_is_only_for_the_admin(client, s, two_posts):
    text = client.get("/whats-new").text
    assert "Online &amp; &lt;new&gt;" in text and "January 5, 2027" in text and "<h3>More</h3>" in text
    assert "<script>alert" not in text and "Not yet" not in text
    assert 'href="/whats-new">What’s new' in client.get("/privacy").text


def test_the_admin_sees_drafts(signed_in, two_posts):
    assert "Draft: only you can see it" in signed_in.get("/whats-new").text


def test_no_link_before_the_first_post(client, monkeypatch):
    monkeypatch.setattr(posts, "every", lambda: [posts.read("draft-later", "# Not yet")])
    assert 'href="/whats-new"' not in client.get("/").text
    assert "nothing here yet" in client.get("/whats-new").text


def test_feed(client, two_posts):
    reply = client.get("/whats-new.xml")
    assert reply.headers["content-type"].startswith("application/atom+xml")
    feed, name = ElementTree.fromstring(reply.content), "{http://www.w3.org/2005/Atom}"
    entry, = feed.findall(name + "entry")
    assert entry.find(name + "title").text == "Online & <new>"
    assert '<a href="/api">the API</a>' in entry.find(name + "content").text
    assert entry.find(name + "updated").text == f"{date(2027, 1, 5)}T00:00:00Z"


def test_announcement(signed_in, s):
    assert 'class="banner"' not in signed_in.get("/").text
    form = {"text": " Offline on <b>Sunday</b> ", "link": "/whats-new", "hours": "24"}
    for wrong in ({"text": " "}, {"text": "x" * 301}, {"link": "javascript:alert(1)"}, {"link": "//evil.example"},
                  {"link": "http://example.com"}, {"hours": "5"}):
        assert signed_in.post("/admin/banner", data=form | wrong).status_code == 422, wrong
    assert signed_in.post("/admin/banner", data=form).status_code == 303
    for address in ("/", "/privacy", "/admin", "/nope"):
        text = signed_in.get(address).text
        assert "Offline on &lt;b&gt;Sunday&lt;/b&gt;" in text and '<a href="/whats-new">Read more</a>' in text, address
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
