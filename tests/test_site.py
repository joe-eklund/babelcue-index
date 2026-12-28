import os
import re
from datetime import UTC, datetime, timedelta

import pytest
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import func, select

from app import auth, sheet, store
from app.models import AdminLog, Passkey, Report, Title
from app.web import path_of
from tests.conftest import ORIGIN

SHOTS = os.environ.get("SHOTS")


def test_pages(client, data):
    home = client.get("/")
    assert home.status_code == 200 and "The Abyss" in home.text
    assert "set-cookie" not in home.headers and "default-src 'none'" in home.headers["content-security-policy"]
    assert home.headers["x-robots-tag"] == "noindex, nofollow"
    abyss = store.find(data, "movie", "The Abyss", 1989)
    reply = client.get(f"/title/{abyss.id}")
    assert (reply.status_code, reply.headers["location"]) == (301, path_of(abyss))
    text = client.get(path_of(abyss)).text
    assert "Burned into the picture" in text and "1:12:25" in text and "community sheet" in text
    assert "/admin" not in text
    show = client.get(path_of(store.find(data, "series", "Angel", 1999))).text
    assert "Season 3" in show and "2 episodes listed" in show and "0:15:26" in show
    for address in ("/about", "/search", "/search?q=nothing+like+it", "/search?page=99", "/robots.txt"):
        assert client.get(address).status_code == 200
    for address in ("/title/999", "/title/x", "/title/99999999999999", "/nope"):
        assert client.get(address).status_code == 404
    assert client.get("/search?page=x").status_code == 422
    assert "<script>alert" not in client.get("/search?q=<script>alert(1)</script>").text


def test_download(client, data):
    reply = client.get("/api/v1/titles.json")
    titles = {(t["name"], t.get("year")): t for t in reply.json()["titles"]}
    abyss = titles["The Abyss", 1989]
    assert {k: abyss[k] for k in abyss if k != "id"} == {
        "kind": "movie", "name": "The Abyss", "year": 1989, "verdict": "single", "leaning": "needed",
        "reports": 1, "languages": ["Russian"], "starts": [190, 3600, 4345], "copies": 2, "burned_in": 1}
    assert titles["Bastille Day", 2016]["also"] == ["the take"]
    assert [(p["season"], p.get("episode")) for p in titles["Angel", 1999]["parts"]] == [(3, 7), (3, 12)]

    etag = reply.headers["etag"]
    same = client.get("/api/v1/titles.json", headers={"If-None-Match": etag})
    assert (same.status_code, same.content) == (304, b"")
    title = store.find(data, "movie", "Dune", 2021)
    title.hidden = True
    store.changed(data)
    data.commit()
    new = client.get("/api/v1/titles.json", headers={"If-None-Match": etag})
    assert new.status_code == 200 and len(new.json()["titles"]) == len(titles) - 1


def test_download_is_limited(client, data):
    replies = [client.get("/api/v1/titles.json") for _ in range(31)]
    assert [r.status_code for r in replies] == [200] * 30 + [429]
    assert 0 < int(replies[-1].headers["retry-after"]) <= 121
    assert client.get("/").status_code == 200


ADMIN = ["/admin", "/admin/add", "/admin/title/1"]


def test_admin_needs_a_session(client, data):
    client.headers["origin"] = ORIGIN
    for address in ADMIN:
        reply = client.get(address)
        assert (reply.status_code, reply.headers.get("location")) == (303, "/admin/sign-in")
    before = data.scalar(select(func.count(Report.id)))
    for address in ("/admin/import", "/admin/remove-sheet", "/admin/add", "/admin/title/1",
                    "/admin/title/1/report", "/admin/report/1/remove", "/admin/sign-out"):
        assert client.post(address, data={"name": "x", "kind": "movie", "answer": "needed"}).status_code == 303
    assert data.scalar(select(func.count(Report.id))) == before
    client.cookies.set("session", "made-up")
    assert client.get("/admin").status_code == 303


def test_other_websites_cannot_post(signed_in, data):
    for origin in ("https://evil.example", "null", ""):
        reply = signed_in.post("/admin/remove-sheet", headers={"origin": origin})
        assert reply.status_code == 403
    assert data.scalar(select(func.count(Report.id))) > 0


def test_setup_link_is_needed_and_works_once(client, s):
    client.headers["origin"] = ORIGIN
    assert client.post("/admin/setup/options", json={"token": "made-up"}).status_code == 403
    token = auth.make_setup_token(s)
    s.commit()
    assert client.post("/admin/setup/options", json={"token": token}).status_code == 200
    assert client.post("/admin/setup", json={"token": token, "credential": {}}).status_code == 400
    assert client.post("/admin/sign-in", json={"credential": {"id": "x", "response": {}}}).status_code == 400
    assert s.scalar(select(func.count(Passkey.id))) == 0


def test_add_correct_and_remove(signed_in, data):
    to = signed_in.post("/admin/add", data={"kind": "series", "name": " New  Show ", "year": "2020"}).headers["location"]
    form = {"answer": "needed", "season": "1", "episodes": "1-3, 5", "languages": "Elvish, French",
            "starts": "0:58:44", "media": "UHD", "delivery": "missing"}
    assert signed_in.post(to + "/report", data=form).status_code == 303
    assert signed_in.post(to + "/report", data=form | {"episodes": "5", "answer": "optional"}).status_code == 303
    title = store.find(data, "series", "New Show", 2020)
    assert sorted((r.episode, r.answer) for r in title.reports) == [
        (1, "needed"), (2, "needed"), (3, "needed"), (5, "optional")]
    assert title.reports[0].copies[0].starts == [3524]
    for wrong in ({"season": "x"}, {"episodes": "many"}, {"starts": "soon"}, {"answer": "maybe"}):
        assert signed_in.post(to + "/report", data=form | wrong).status_code == 422
    assert signed_in.post("/admin/add", data={"kind": "movie", "name": "!!"}).status_code == 422
    assert signed_in.post(to, data={"name": "Newer Show", "year": "2021"}).status_code == 303
    assert signed_in.get(to).status_code == 200 and signed_in.get("/admin").status_code == 200
    assert "Corrected New Show (2020) to Newer Show (2021)" in signed_in.get("/admin").text
    signed_in.post("/admin/sign-out")
    assert signed_in.get("/admin").status_code == 303


@pytest.fixture
def browser():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        yield browser
        browser.close()


def test_passkey_in_a_browser(site, data, browser, monkeypatch):
    from tests.conftest import SAMPLE

    monkeypatch.setattr(sheet, "download", lambda link: SAMPLE)
    page = browser.new_page()
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    tools = page.context.new_cdp_session(page)
    tools.send("WebAuthn.enable")
    tools.send("WebAuthn.addVirtualAuthenticator", {"options": {
        "protocol": "ctap2", "transport": "internal", "hasResidentKey": True,
        "hasUserVerification": True, "isUserVerified": True, "automaticPresenceSimulation": True}})
    token = auth.make_setup_token(data)
    data.commit()
    page.goto(f"{site}/admin/setup#{token}")
    page.get_by_label("Name of this passkey").fill("Laptop")
    page.get_by_role("button", name="Add passkey").click()
    expect(page.get_by_role("heading", name="Admin")).to_be_visible()
    expect(page.get_by_role("cell", name="Laptop")).to_be_visible()

    page.get_by_role("button", name="Sign out", exact=True).click()
    page.goto(f"{site}/admin")
    page.get_by_role("button", name="Sign in with a passkey").click()
    expect(page.get_by_role("heading", name="Admin")).to_be_visible()
    page.get_by_role("button", name="Import the sheet again").click()
    expect(page.get_by_text("Imported the community sheet").first).to_be_visible()
    assert not problems

    # The same link again, and then no known passkey.
    page.goto(f"{site}/admin/setup#{token}")
    page.reload()
    page.get_by_role("button", name="Add passkey").click()
    expect(page.get_by_role("alert")).to_contain_text("expired or was used already")
    data.query(Passkey).delete()
    data.commit()
    page.goto(f"{site}/admin/sign-in")
    page.get_by_role("button", name="Sign in with a passkey").click()
    expect(page.get_by_role("alert")).to_contain_text("not known here")


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_pages_fit_and_load_only_from_here(site, data, browser, scheme):
    titles = [path_of(t) for t in data.scalars(select(Title).where(Title.name.in_(["The Abyss", "Angel", "The 100"])))]
    for width in (1280, 375, 320):
        page = browser.new_page(viewport={"width": width, "height": 800}, color_scheme=scheme)
        seen, problems = [], []
        page.on("request", lambda r, seen=seen: seen.append(r.url))
        page.on("console", lambda m, p=problems: p.append(m.text) if m.type in ("error", "warning") else None)
        for address in ["/", "/search", "/search?q=abyss", "/about", *titles]:
            page.goto(site + address)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (address, width)
        assert not problems and all(re.match(site, url) for url in seen)
        page.close()


def test_light_and_dark_button(site, data, browser):
    page = browser.new_context(color_scheme="light").new_page()
    page.goto(site)
    color = "getComputedStyle(document.querySelector('main')).backgroundColor"
    light = page.evaluate(color)
    page.get_by_role("button", name="Switch to dark mode").click()
    dark = page.evaluate(color)
    assert dark != light
    page.goto(f"{site}/about")  # remembered on the next page
    assert page.evaluate(color) == dark
    page.get_by_role("button", name="Switch to light mode").click()
    assert page.evaluate(color) == light
    page.emulate_media(color_scheme="dark")  # follows the computer again
    assert page.evaluate(color) == dark
    expect(page.get_by_role("button", name="Switch to light mode")).to_be_visible()


def test_overview_tells_about_backups(signed_in, data):
    assert "None saved yet" in signed_in.get("/admin").text
    store.log(data, store.BACKUP)
    data.commit()
    text = signed_in.get("/admin").text
    assert "Last saved on" in text and "too long ago" not in text
    data.query(AdminLog).update({"at": datetime.now(UTC) - timedelta(days=3)})
    data.commit()
    assert "too long ago" in signed_in.get("/admin").text


def test_contact(client, monkeypatch):
    from app.config import get_settings

    assert "no subtitles to download" in client.get("/").text
    text = client.get("/about").text
    assert 'id="contact"' in text and "mailto:" not in text and "Please open an issue" in text
    monkeypatch.setattr(get_settings(), "contact_email", "contact@example.com")
    assert 'href="mailto:contact@example.com"' in client.get("/about").text
