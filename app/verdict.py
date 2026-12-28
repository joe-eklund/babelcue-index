"""Works out a verdict from reports. The only place that decides or names one."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from app.config import Settings

ANSWERS = {"needed": "Needed", "optional": "Optional", "not_needed": "Not needed"}


@dataclass(frozen=True)
class Verdict:
    code: str  # also the style of the label
    label: str
    reports: int
    leaning: str | None  # what most reports say, None if they disagree


NONE = Verdict("none", "No reports yet", 0, None)


def decide(answers: Iterable[str], rules: Settings) -> Verdict:
    counts = Counter(answers)
    total = counts.total()
    if not total:
        return NONE
    answer, most = counts.most_common(1)[0]
    if total == 1:
        return Verdict("single", "Reported as " + ANSWERS[answer].lower(), 1, answer)
    share = most / total
    if total >= rules.settled_from and share >= rules.settled_share:
        return Verdict(answer, ANSWERS[answer], total, answer)
    if share >= rules.probably_share:
        label = "Probably " + ANSWERS[answer].lower()
        return Verdict(f"probably_{answer}", label, total, answer)
    return Verdict("disagree", "People disagree", total, None)
