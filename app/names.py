"""Names of titles, and the form of a name that is compared."""

import re
import unicodedata

_ARTICLE_LAST = re.compile(r"^(.*), ?(The|A|An|Das|Der|Die|Le|La|Les|L'|El|Il)$", re.IGNORECASE)
_ARTICLE_INSIDE = re.compile(r"^([^:]*), (The|A|An)(: .*)$")  # Hobbit, The: An Unexpected Journey
# Also takes typing slips such as "(2010" and "(1986+".
_YEAR = re.compile(r"\s*[(\[]((?:19|20)\d\d)[^)\]]{0,2}[)\]]?\s*")


def key(name: str) -> str:
    """'The Office (US)' and 'the office US' are the same."""
    text = unicodedata.normalize("NFKD", name.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.replace("&", " and ").replace("'", "").replace("’", "")
    return re.sub(r"[\W_]+", " ", text).strip()


def tidy(raw: str) -> tuple[str, int | None]:
    """'Abyss, The (1989)' becomes ('The Abyss', 1989)."""
    text = re.sub(r"\s+", " ", raw).strip()
    year = None
    if found := _YEAR.search(text):
        year = int(found[1])
        text = f"{text[: found.start()]} {text[found.end():]}".strip()
    text = _ARTICLE_INSIDE.sub(r"\2 \1\3", text)
    if found := _ARTICLE_LAST.match(text):
        text = f"{found[2]} {found[1]}"
    return text, year
