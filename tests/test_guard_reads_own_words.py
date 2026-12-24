"""The guard finds a word the owner's line holds, whatever letters it is made of."""

from __future__ import annotations

import pytest

from packages.tailor.guard import SourceCorpus, check
from packages.tailor.parse import ParsedResume
from packages.tailor.rewrite import judge

LINES = [
    "Wrote a résumé parser that reads 40 layouts for the café's hiring page.",
    "Fitted a line to the tide readings and reported its R² of 0.81.",
    "Called sp_send_reading_to_endpoint from the nightly job for 12 buoys.",
    "Built the harbour page in Next.js and Node.js with a tide chart.",
]


def _corpus(*lines: str) -> SourceCorpus:
    resume = ["Projects", "Tide Watch   [GitHub]", *(f"• {line}" for line in lines)]
    skills = "Tools: Next.js, Node.js, R, REST APIs"
    return SourceCorpus.from_resume(
        ParsedResume(
            raw_lines=[*resume, "Skills", skills],
            sections={"projects": resume[1:], "skills": [skills]},
        )
    )


@pytest.mark.parametrize("line", LINES)
def test_a_line_backs_itself(line: str) -> None:
    corpus = _corpus(*LINES)

    assert check(line, corpus, scope=corpus.locate(line)).ok
    # And with its last words first, which is a rewrite that adds nothing.
    head, joint, tail = line.rstrip(".").rpartition(" for " if " for " in line else " with ")
    if head:
        moved = f"{joint.strip().capitalize()} {tail}, {head[0].lower()}{head[1:]}."
        assert "unsupported" not in (judge(line, moved, corpus, fabrication_guard=True)[0] or "")
        assert "this entry does not" not in (judge(line, moved, corpus)[0] or "")


@pytest.mark.parametrize("line", LINES[:2])
def test_a_piece_of_a_word_backs_nothing(line: str) -> None:
    # "résumé" was read as "r" and "sum", so it backed the language R.
    corpus = SourceCorpus.from_texts(line)

    refused, _ = judge(line, f"{line.rstrip('.')} in R.", corpus, fabrication_guard=True)

    assert refused
