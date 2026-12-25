"""How far one typed word is from another, and what a short one stands for."""

from __future__ import annotations

from functools import lru_cache

from packages.matching.question_vocab import CONTROL, CORRECTABLE, FILLER, STRUCTURE
from packages.matching.roles import exact_role
from packages.matching.skill_vocab import normalize_skill


def one_edit_apart(left: str, right: str) -> bool:
    """One letter added, dropped, changed, or two neighbours swapped."""
    if left == right or abs(len(left) - len(right)) > 1:
        return False
    start = 0
    while start < min(len(left), len(right)) and left[start] == right[start]:
        start += 1
    a, b = left[start:], right[start:]
    return a[1:] == b[1:] or a[1:] == b or a == b[1:] or (a[:2] == b[:2][::-1] and a[2:] == b[2:])


#: "jr", "sw". One letter begins too many words.
_SHORTEST_ABBREVIATION = 2


def abbreviates(short: str, full: str) -> bool:
    """ "mktg" for "marketing", "biz" for "business": its letters, in order, from the first."""
    is_shorter = _SHORTEST_ABBREVIATION <= len(short) <= len(full) - 2
    if not is_shorter or short[0] != full[0] or not short.isalpha():
        return False
    rest = iter(full)
    return all(letter in rest for letter in short.replace("z", "s"))


@lru_cache(maxsize=1)
def _slips() -> dict[str, str]:
    """Everyday words with one letter dropped or two swapped: "hav", "waht"."""
    slips: dict[str, str] = {}
    for word in FILLER:
        if len(word) < 4 or not word.isalpha():
            continue
        dropped = {word[:i] + word[i + 1 :] for i in range(1, len(word))}
        swapped = {word[:i] + word[i + 1] + word[i] + word[i + 2 :] for i in range(len(word) - 1)}
        for typed in (dropped | swapped) - FILLER - CONTROL - STRUCTURE:
            if normalize_skill(typed) is None and exact_role(typed) is None:
                slips[typed] = word
    return slips


def corrected_words(text: str) -> tuple[str, tuple[tuple[str, str], ...]]:
    changes: dict[str, str] = {}
    text = " ".join(_slips().get(word, word) for word in text.split())
    for word in text.split():
        singular = word.removesuffix("s")
        forms = {word, singular, f"{word}s", f"{singular}ies"}
        if len(word) < 5 or forms & CORRECTABLE or word in FILLER | CONTROL | STRUCTURE:
            continue
        meant = {known for known in CORRECTABLE if one_edit_apart(word, known)}
        if not meant and word != singular:
            meant = {f"{known}s" for known in CORRECTABLE if one_edit_apart(singular, known)}
        if len(meant) == 1:
            changes[word] = meant.pop()
    return " ".join(changes.get(word, word) for word in text.split()), tuple(changes.items())
