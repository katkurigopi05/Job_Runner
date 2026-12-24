"""What a model is told when its rewrite was refused, for one more try.

A refusal used to end the line: the source was kept and the model never heard
why. Most refusals name something small, a word added or a tool left out, so
the reason goes back once as an instruction. This module only words the
request. The second answer goes through the same checks as the first, in
`rewrite.py`, and nothing here can accept a line.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from packages.llm.prompts import TAILOR_REPAIR_SYSTEM, TAILOR_UNGUARDED_REPAIR_SYSTEM
from packages.tailor.guard import GuardReport

#: Extra calls one line may cost.
MAX_REPAIRS = 1

#: Refusals a second try cannot answer, each with why.
NOT_REPAIRABLE = {
    "model returned nothing": "there is no line to correct",
    "it could not be used": "it does not say what was wrong",
}

#: `GuardReport.summary` lists each claim as `kind 'text': why`.
_CLAIM = re.compile(r"""\b[a-z_]+ ('[^']*'|"[^"]*"): """)
_UNSUPPORTED = re.compile(r"\d+ unsupported: ")

#: The refusals of `rewrite.vet` and `scope.enlarges`, and what each asks for.
#: First match wins. The quoted words come from the bullet or from the model's
#: own line, both of which are already in the request.
_INSTRUCTIONS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), told)
    for pattern, told in (
        (r"drops (?:the figures? )?(.+?) — ", "Keep {0}, written as the original bullet has it."),
        (
            r"changes the figures? (.+?): the rewrite says (.+)",
            "Keep {0} exactly as the original bullet has it, and do not write {1}.",
        ),
        (
            r"swaps (.+?) between the things",
            "Keep {0} each with the thing it counts in the original bullet.",
        ),
        (r"leaves out (.+?), which ", "Keep {0}, which changes what the bullet claims."),
        (r"takes (.+) from the posting;", "Leave out {0}: the résumé does not support it."),
        (r"names (.+); this entry does not", "Leave out {0}: the original does not name it."),
        (r"adds (.+), which your line does not say", "Leave out {0}, and add nothing instead."),
        (
            r"ties (.+) to something your line",
            "Say {0} only of the thing the original bullet says it of.",
        ),
        (
            r"says (.+) where your line says (.+): another line",
            "Write {1}, not {0}: that is from another bullet.",
        ),
        (
            r"puts (.+) on something your line does not count",
            "Keep {0} with the thing it counts in the original bullet.",
        ),
        (
            r"adds ('[^']+') to ('[^']+'), which changes the figure",
            "Write {1} without {0}, as the original bullet does.",
        ),
        (
            r"drops ('[^']+') before ('[^']+'), which",
            "Write {0} before {1}, as the original bullet does.",
        ),
        (
            r"says something your line does not: (.+)",
            "Say only what the original bullet says. A reader found this difference: {0}",
        ),
        (r"adds (.+) as a second thing you did", "Leave out {0}: keep to the original's action."),
        (
            r"says (.+), which (?:is more than your line says|your line does not say you did)",
            "Leave out {0}: it claims more than the original bullet.",
        ),
        (
            r"says (.+) as your own work, where",
            "Do not give {0} as the owner's own work: the original says it was shared.",
        ),
        (
            r"says (.+) was so, where",
            "Do not say {0} was so: the original says it was not.",
        ),
        (
            r"says something was not done",
            "Do not say something was not done: the original does not say it.",
        ),
        (
            r"raises claim strength from (.+) to (.+?); ",
            "Keep {0}, and do not write {1}: that claims more than the original bullet.",
        ),
        (
            r"combines (.+) — each appears",
            "Do not put these together, the original does not: {0}.",
        ),
        (r"leaves a blank for someone else to fill in: (.+)", "Leave out {0}: write no blanks."),
        (
            r"keeps only \S+ of the original's wording",
            "Stay closer to the original bullet: keep most of its words and change only a few.",
        ),
        (
            r"rewrite is disproportionately longer",
            "Make it about as long as the original bullet.",
        ),
    )
)


@dataclass(frozen=True)
class Checked:
    """One answer from the model, after every check."""

    candidate: str
    report: GuardReport
    #: Whether it says anything the source line does not already say.
    substantive: bool
    #: Why it may not be used, or None.
    refused: str | None = None
    #: Everything a second try would be asked to correct: the refusal's
    #: reasons, or a kept line's marks (guard off).
    findings: tuple[str, ...] = ()
    #: The posting's terms it took while the guard was off. The owner asked
    #: for those, so a second try is never told to take them out.
    offered: frozenset[str] = frozenset()
    #: Why the guard refused it, when the second opinion kept it all the same.
    cleared: str | None = None
    #: How many times a second opinion was asked for.
    opinions: int = 0
    #: One was asked for and did not come.
    opinion_missing: bool = False

    @property
    def to_correct(self) -> tuple[str, ...]:
        """`findings`, without the marks that are only about an offered term."""
        return tuple(
            found
            for found in self.findings
            if not any(term.lower() in found.lower() for term in self.offered)
        )


def is_better(second: Checked, first: Checked) -> bool:
    """Whether the second try replaces the first."""
    if second.refused is not None:
        return False
    if first.refused is not None:
        return True
    # A marked line the owner can read beats no rewrite, so the source line
    # handed back does not replace it.
    return (
        second.substantive
        and second.offered >= first.offered
        and len(second.to_correct) < len(first.to_correct)
    )


def system_prompt(enforced: bool) -> str:
    """The first prompt's rules, and how to correct a line."""
    return (TAILOR_REPAIR_SYSTEM if enforced else TAILOR_UNGUARDED_REPAIR_SYSTEM).text


def instruction(reason: str) -> str | None:
    """What to do about one refusal, or None when a second try cannot help."""
    if reason in NOT_REPAIRABLE:
        return None
    if _UNSUPPORTED.match(reason):
        claims = _CLAIM.findall(reason)
        if claims:
            return f"Leave out {', '.join(claims)}: the original bullet does not say it."
    for pattern, told in _INSTRUCTIONS:
        found = pattern.match(reason)
        if found:
            return told.format(*found.groups())
    # A check worded after this was written still says what is wrong.
    return f"Correct this: the rewrite {reason}."


def request(first: str, line: str, reasons: Sequence[str]) -> str | None:
    """The second request, or None when no reason can be acted on.

    `first` is the first request whole. It ends where the model's line goes.
    """
    told = [text for reason in reasons if (text := instruction(reason)) is not None]
    if not told:
        return None
    changes = "\n".join(f"- {text}" for text in told)
    return f"{first}\n{line}\n\nWHAT TO CHANGE IN THAT REWRITE:\n{changes}\n\nCorrected bullet:"
