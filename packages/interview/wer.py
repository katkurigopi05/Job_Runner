"""Word error rate (WER) for the local transcriber.

WER = (substitutions + deletions + insertions) / reference words, from a
word-level Levenshtein alignment of normalised text. Normalising lowercases,
strips punctuation and collapses whitespace; numbers stay as written ("42" and
"forty two" differ), and a decimal point or thousands comma inside a number is
kept. The overall WER sums edits over summed reference words, so long clips
weigh more than short ones. No dependency beyond the standard library.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

# Punctuation is anything not a word character or whitespace, except "." or ","
# sitting between two digits (3.5, 1,000).
_PUNCTUATION = re.compile(r"(?!(?<=\d)[.,](?=\d))[^\w\s]")


@dataclass(frozen=True)
class ClipScore:
    """Edit counts for one clip; holds no transcript text."""

    name: str
    reference_words: int
    substitutions: int
    deletions: int
    insertions: int

    @property
    def errors(self) -> int:
        return self.substitutions + self.deletions + self.insertions

    @property
    def wer(self) -> float:
        return self.errors / self.reference_words


def normalise(text: str) -> list[str]:
    """Lowercase, strip punctuation, split on whitespace."""
    return _PUNCTUATION.sub("", text.lower()).split()


def _edit_counts(ref: Sequence[str], hyp: Sequence[str]) -> tuple[int, int, int]:
    """(substitutions, deletions, insertions) of a minimum-cost alignment."""
    # Each cell holds (total, subs, dels, ins); rows over ref, columns over hyp.
    prev = [(j, 0, 0, j) for j in range(len(hyp) + 1)]
    for i, ref_word in enumerate(ref, start=1):
        row = [(i, 0, i, 0)]
        for j, hyp_word in enumerate(hyp, start=1):
            diag = prev[j - 1]
            if ref_word == hyp_word:
                row.append(diag)
                continue
            up, left = prev[j], row[j - 1]
            row.append(
                min(
                    (diag[0] + 1, diag[1] + 1, diag[2], diag[3]),
                    (up[0] + 1, up[1], up[2] + 1, up[3]),
                    (left[0] + 1, left[1], left[2], left[3] + 1),
                )
            )
        prev = row
    _, subs, dels, ins = prev[-1]
    return subs, dels, ins


def score(reference: str, hypothesis: str, name: str = "") -> ClipScore:
    """Score one hypothesis against its true transcript.

    Raises ValueError when the reference has no words: WER is undefined there.
    """
    ref = normalise(reference)
    if not ref:
        raise ValueError("reference transcript has no words; WER is undefined")
    subs, dels, ins = _edit_counts(ref, normalise(hypothesis))
    return ClipScore(
        name=name, reference_words=len(ref), substitutions=subs, deletions=dels, insertions=ins
    )


def overall_wer(clips: Sequence[ClipScore]) -> float:
    """Summed edits over summed reference words."""
    words = sum(c.reference_words for c in clips)
    if words == 0:
        raise ValueError("no scored clips; overall WER is undefined")
    return sum(c.errors for c in clips) / words
