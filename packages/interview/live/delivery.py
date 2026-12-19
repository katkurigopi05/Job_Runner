"""Words, pace and fillers from a transcript, by the Coach's rules (`coach_metrics`).

One counting for both ends of an answer: `speech._metrics` measures the final
transcript with it, and `live` measures each partial for the coaching strip
(Wave 2). Code only, never a model. The hint is one line from `HINTS` or None.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Final, Literal

from packages.interview import coach_metrics
from packages.interview.live.contracts import LiveDelivery, Pace

#: Below this many words a pace or a filler rate says nothing yet.
MIN_LIVE_WORDS: Final = 15

HintKey = Literal["fast", "fillers", "slow"]
#: The only hints the strip can show, most pressing first.
HINTS: Final[dict[HintKey, str]] = {
    "fast": "Slow down a little",
    "fillers": "Pause instead of filler words",
    "slow": "Pick up the pace a little",
}


def tokens(text: str) -> list[str]:
    """The words of `text`, lower-cased, as the Coach splits them."""
    return coach_metrics._WORD_RE.findall(text.lower())


def fillers(text: str, words: list[str]) -> Counter[str]:
    """Filler phrases and um-type words, as the Coach finds them."""
    found = Counter(coach_metrics._extract_fillers(text, words))
    found.update(word for word in words if word in coach_metrics.UM_TOKENS)
    return found


def words_per_minute(words: int, seconds: float) -> float | None:
    return round(60 * words / seconds, 1) if seconds > 0 and words > 0 else None


def pace(wpm: float | None) -> Pace:
    """The Coach's pace band (`pace_status`: 120 to 175 passes), with its direction."""
    if wpm is None:
        return "not_measured"
    if coach_metrics.pace_status(wpm) == "pass":
        return "good"
    return "slow" if wpm < 120 else "fast"


def too_many_fillers(found: Mapping[str, int], words: int) -> bool:
    """Ums past the Coach's pass band, or other fillers past its flag line."""
    if words <= 0:
        return False
    ums = sum(n for word, n in found.items() if word.lower() in coach_metrics.UM_TOKENS)
    others = sum(found.values()) - ums
    return (
        coach_metrics.um_status(ums * 100.0 / words) != "pass"
        or coach_metrics.filler_status(others * 100.0 / words) == "flag"
    )


def live(text: str, audio_s: float) -> LiveDelivery | None:
    """The open answer's delivery so far, or None below MIN_LIVE_WORDS words."""
    words = tokens(text)
    if len(words) < MIN_LIVE_WORDS:
        return None
    found = fillers(text, words)
    wpm = words_per_minute(len(words), audio_s)
    band = pace(wpm)
    hint: str | None = None
    if band == "fast":
        hint = HINTS["fast"]
    elif too_many_fillers(found, len(words)):
        hint = HINTS["fillers"]
    elif band == "slow":
        hint = HINTS["slow"]
    return LiveDelivery(
        words=len(words),
        words_per_minute=wpm,
        pace=band,
        filler_count=found.total(),
        fillers_per_100_words=round(found.total() * 100.0 / len(words), 2),
        hint=hint,
    )


__all__ = [
    "HINTS",
    "MIN_LIVE_WORDS",
    "fillers",
    "live",
    "pace",
    "tokens",
    "too_many_fillers",
    "words_per_minute",
]
