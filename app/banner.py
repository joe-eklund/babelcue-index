"""An announcement at the top of every page, for what can't wait for a post."""

import re
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import store
from app.models import Banner

HOURS = {"0": "Until I take it down", "1": "1 hour", "6": "6 hours",
         "24": "1 day", "72": "3 days", "168": "1 week"}
KEEP = 10  # seconds

_read: tuple[float, Banner | None] | None = None


def refresh(s: Session) -> None:
    """Called with every request that uses the database. The pages themselves don't ask for it."""
    global _read
    if _read is None or time.monotonic() - _read[0] > KEEP:
        found = s.scalar(select(Banner))
        if found:
            s.expunge(found)
        _read = time.monotonic(), found


def current() -> Banner | None:
    found = _read[1] if _read else None
    return found if found and (found.until is None or found.until > datetime.now(UTC)) else None


def forget() -> None:
    global _read
    _read = None


def put(s: Session, text: str, link: str, hours: str) -> None:
    text, link = " ".join(text.split()), link.strip()
    if not text or len(text) > 300:
        raise ValueError("Please enter a text of up to 300 characters.")
    if link and not re.fullmatch(r"/(?![/\\])[^\s\\]*|https://[^\s/\\]+(/\S*)?", link):
        raise ValueError("The link has to start with https://, or with / for a page on this website.")
    if hours not in HOURS:
        raise ValueError("Please choose from the list how long it stays.")
    s.execute(delete(Banner))
    s.add(Banner(id=1, text=text, link=link or None,
                 until=datetime.now(UTC) + timedelta(hours=int(hours)) if hours != "0" else None))
    store.log(s, f"Announced: {text}")


def remove(s: Session) -> None:
    if s.execute(delete(Banner)).rowcount:
        store.log(s, "Took the announcement down")
