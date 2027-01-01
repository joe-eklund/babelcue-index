"""The tests need PostgreSQL (TEST_DATABASE_URL). The sheet is made up here: the real one is
never part of this repository."""

import io
import os
import threading
import time

import openpyxl
import psycopg
import pytest
import uvicorn
from sqlalchemy import text

SERVER = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres:test@localhost:55434/postgres")
WORKER = os.environ.get("PYTEST_XDIST_WORKER", "gw0")  # each has its own database and port
NAME = f"index_test_{WORKER}"
PORT = 8100 + int(WORKER[2:])
os.environ["DATABASE_URL"] = SERVER.rsplit("/", 1)[0] + f"/{NAME}"
os.environ["SITE_URL"] = f"http://localhost:{PORT}"
os.environ["PAGES_PER_MINUTE"] = "100000"
os.environ["FIND_NUMBERS"] = "false"

from app import db, sheet  # noqa: E402
from app.main import create_app  # noqa: E402

ORIGIN = os.environ["SITE_URL"]


def make_sheet(movies=(), none=(), shows=()) -> bytes:
    book = openpyxl.Workbook()
    book.remove(book.active)
    for name, rows in (("Blu-Rays", movies), ("No Subtitles", none), ("TV Shows", shows)):
        page = book.create_sheet(name)
        page.append(["head"])
        for row in rows:
            page.append(list(row))
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


SAMPLE = make_sheet(
    movies=[
        ("BD", "US", "Abyss, The (1989)", "01:12:25", "A Russian word: secret plot", "Hardcoded"),
        ("UHD", "UK", "Abyss, The (1989) (Extended Cut)", "0:03:10\n1:00:00", "Russian", "Seperate"),
        ("BD", "US", "Dune (2021)", "00:10:00", "", "Forced"),
        ("BD", "US", "Taken Away", "All", "French", "Separate"),
        ("BD", "US", "Taken Away (2008)", "", "", "Separate"),
        ("BD", "US", "Bastille Day (aka The Take) (2016)", "0:01:00", "French", "Forced"),
        ("BD", "US", "Silent (2001)", "0:01:00", "Spanish, not subtitled", "Forced"),
    ],
    none=[
        ("Dune", True, "No foreign dialogue"), ("12 Angry Men (1957)", True, None),
        ("Unsure (1999)", False, ""), ("Odd (2000)", True, "Hardcoded subs at 0:26:18"),
    ],
    shows=[
        ("BD", "US", "100, The", "1-2", "Hardcoded", None, None, None, "Trigedasleng"),
        ("BD", "US", "Angel (1999)", 3, "Forced", None, "7, 12", None, "Italian", "E07: 0:15:26"),
        ("BD", "US", "Lost Season", "Set 32", "Forced"),
    ],
)


@pytest.fixture(scope="session")
def database():
    with psycopg.connect(SERVER, autocommit=True, connect_timeout=5) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {NAME} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {NAME}")
    db.migrate()


@pytest.fixture
def s(database):
    with db.session() as session:
        session.execute(text("TRUNCATE title, alias, report, copy, change, passkey, token, admin_log, banner, details, "
                             "sheet_state "
                             "RESTART IDENTITY CASCADE"))
        session.commit()
        from app import banner, details, export, view
        banner.forget()
        details.forget()
        export._file = view._facts = None
        yield session


@pytest.fixture
def data(s):
    sheet.save(s, sheet.read(SAMPLE))
    s.commit()
    return s


@pytest.fixture
def client(s):
    from fastapi.testclient import TestClient

    with TestClient(create_app(), base_url=ORIGIN, follow_redirects=False) as client:
        yield client


@pytest.fixture
def signed_in(client, s):
    from app import auth

    client.cookies.set("session", auth.start_session(s))
    client.headers["origin"] = ORIGIN
    s.commit()
    return client


@pytest.fixture
def site(s):
    server = uvicorn.Server(uvicorn.Config(create_app(), port=PORT, log_level="warning"))
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    yield ORIGIN
    server.should_exit = True
    thread.join()
