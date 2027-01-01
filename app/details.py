"""What somebody who runs their own index says about it: its name, and texts for two pages."""

import re
import time
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import store
from app.config import get_settings
from app.models import Details

LONGEST = {"name": 40, "about": 2000, "privacy": 4000}
KEEP = 10  # seconds

_read: tuple[float, Details | None] | None = None


def refresh(s: Session) -> None:
    """Called with every request that uses the database. The pages themselves don't ask for it."""
    global _read
    if _read is None or time.monotonic() - _read[0] > KEEP:
        found = s.scalar(select(Details))
        if found:
            s.expunge(found)
        _read = time.monotonic(), found


def current() -> Details:
    """Empty on index.babelcue.com, whose pages say it all themselves."""
    found = _read[1] if _read else None
    if found and not get_settings().is_community:
        return found
    return Details(name="", about="", privacy="", checked=False)


def forget() -> None:
    global _read
    _read = None


def paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]


def put(s: Session, name: str, about: str, privacy: str, checked: bool) -> None:
    values = {"name": " ".join(name.split()), "about": about.replace("\r\n", "\n").strip(),
              "privacy": privacy.replace("\r\n", "\n").strip()}
    for what, value in values.items():
        if "\0" in value or len(value) > LONGEST[what]:
            raise ValueError(f"Please keep the text to {LONGEST[what]:,} characters.")
    row = s.get(Details, 1)
    if not row:
        row = Details(id=1, name="", about="", privacy="")
        s.add(row)
    if row.privacy != values["privacy"]:
        row.privacy_at = datetime.now(UTC)
    for what, value in values.items():
        setattr(row, what, value)
    row.checked = checked
    store.log(s, "Changed the name or texts of this index")
