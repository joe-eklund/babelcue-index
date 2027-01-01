"""The name and texts of somebody's own index."""

import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings
from app.models import AdminLog, Details

FORM = {"name": " Our  Index ", "about": "Two friends run this.\r\n\r\nSee https://example.com/us <b>now</b>",
        "privacy": "Our proxy keeps a log for a week."}


def test_name_and_texts(signed_in, s):
    assert "Please check the Privacy page" in signed_in.get("/admin").text
    assert signed_in.post("/admin/details", data=FORM | {"checked": "true"}).status_code == 303
    for address in ("/", "/privacy", "/nope"):
        text = signed_in.get(address).text
        assert "<small>Our Index</small>" in text and "| Our Index</title>" in text, address
    about, privacy, admin = (signed_in.get(p).text for p in ("/about", "/privacy", "/admin"))
    assert "<p>Two friends run this.</p>" in about and 'href="https://example.com/us"' in about
    assert "&lt;b&gt;now&lt;/b&gt;" in about and "<b>now" not in about
    assert "Our proxy keeps a log for a week." in privacy
    assert "Please check the Privacy page" not in admin
    assert s.query(AdminLog).count() == 1
    first = s.get(Details, 1).privacy_at
    signed_in.post("/admin/details", data=FORM | {"about": ""})
    s.expire_all()
    assert s.get(Details, 1).privacy_at == first  # only a new privacy text changes the date
    assert "Two friends" not in signed_in.get("/about").text
    signed_in.post("/admin/details", data={})
    assert "<small>" not in signed_in.get("/").text and "|" not in signed_in.get("/").text.split("</title>")[0]


def test_what_is_refused(signed_in, client, s):
    for wrong in ({"name": "x" * 41}, {"about": "x" * 2001}, {"privacy": "x" * 4001}, {"about": "a\0b"}):
        assert signed_in.post("/admin/details", data=FORM | wrong).status_code == 422, wrong
    client.cookies.clear()
    assert client.post("/admin/details", data=FORM).headers["location"] == "/admin/sign-in"
    assert s.query(Details).count() == 0


def test_the_communitys_index_keeps_its_own_texts(signed_in, monkeypatch):
    signed_in.post("/admin/details", data=FORM)
    monkeypatch.setattr(Settings, "is_community", True)
    assert all("Our Index" not in signed_in.get(p).text for p in ("/", "/about", "/privacy", "/admin"))
    assert "About this index" not in signed_in.get("/admin").text
    assert "Our proxy" not in signed_in.get("/privacy").text
    assert signed_in.post("/admin/details", data=FORM).status_code == 404


def test_contact_source_and_backups(signed_in, monkeypatch):
    settings = get_settings()
    assert "None saved yet" in signed_in.get("/admin").text
    monkeypatch.setattr(settings, "contact", "https://example.com/contact")
    monkeypatch.setattr(settings, "source_link", "https://example.com/code")
    monkeypatch.setattr(settings, "show_backups", False)
    for address in ("/about", "/privacy"):
        text = signed_in.get(address).text
        assert 'href="https://example.com/contact"' in text and "mailto:" not in text
        assert '<a href="https://example.com/code">Source code</a>' in text
    assert "None saved yet" not in signed_in.get("/admin").text


def test_contact_and_source_have_to_be_usable():
    for good in ("me@example.com", "https://example.com/contact"):
        assert Settings(contact=good).contact == good
    for wrong in ({"contact": "javascript:alert(1)"}, {"contact": "me"}, {"contact": ""},
                  {"source_link": "http://example.com"}, {"source_link": "javascript:x"}):
        with pytest.raises(ValidationError):
            Settings(**wrong)
