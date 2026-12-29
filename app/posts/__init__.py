"""What's new: each post is a Markdown file in this folder.

2027-01-05-online.md is a post of that day, and its first line is the title. A file that starts with
draft- is only shown to the admin. To publish it, put the date in place of "draft".
"""

import re
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path

from markdown_it import MarkdownIt
from markupsafe import Markup

FOLDER = Path(__file__).parent
_NAME = re.compile(r"(draft|\d{4}-\d\d-\d\d)-([a-z0-9-]+)")


@dataclass(frozen=True)
class Post:
    slug: str
    day: date | None  # None for a draft
    title: str
    html: Markup


def read(name: str, text: str) -> Post:
    found = _NAME.fullmatch(name)
    first, _, rest = text.strip().partition("\n")
    if not found or not first.startswith("# "):
        raise ValueError(f"{name}: needs a name such as 2027-01-05-online.md, and a title in the first line")
    markdown = MarkdownIt("commonmark", {"html": False})
    parts = markdown.parse(rest)
    for part in parts:  # the title of the post is the h2
        if part.type in ("heading_open", "heading_close"):
            part.tag = f"h{min(int(part.tag[1]) + 1, 6)}"
    return Post(found[2], None if found[1] == "draft" else date.fromisoformat(found[1]), first[2:].strip(),
                Markup(markdown.renderer.render(parts, markdown.options, {})))


@lru_cache
def every() -> list[Post]:
    """Drafts first, then the newest."""
    posts = [read(f.stem, f.read_text("utf-8")) for f in FOLDER.glob("*.md")]
    return sorted(posts, key=lambda p: (p.day or date.max, p.slug), reverse=True)


def published() -> list[Post]:
    return [p for p in every() if p.day]
