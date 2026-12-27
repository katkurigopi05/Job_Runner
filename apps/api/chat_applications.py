"""How many of the owner's own applications, answered from the database in code.

Every word of the question has to be accounted for. One that names an employer, a
reason or anything else this does not read is left to the fuller path.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.career.analytics import EmployerReply, employer_replies
from packages.core.enums import ApplicationStatus, Outcome
from packages.core.models import Application, ApplicationEvent, Posting
from packages.core.notify import needs_owner
from packages.matching.posting_stats import says_title, window_bounds
from packages.matching.question_form import CountForm, Jobs
from packages.matching.question_vocab import PERIOD, POSTINGS, words
from packages.matching.question_words import is_title, period, plain, singular
from packages.matching.roles import exact_role


class Counted(StrEnum):
    ALL = "all"
    SUBMITTED = "submitted"
    NOT_SENT = "not sent"
    FAILED = "failed"
    IN_PROGRESS = "in progress"
    WAITING = "waiting"
    REJECTED = "rejected"
    INTERVIEW = "interview"
    OFFER = "offer"
    ASSESSMENT = "assessment"
    HEARD_BACK = "heard back"


@dataclass(frozen=True)
class OwnCount:
    counted: Counted
    window: str | None = None
    #: Words the job's title has to say.
    title: str | None = None


#: The first that matches decides, so "waiting to be submitted" is not "submitted".
_KINDS: tuple[tuple[str, Counted], ...] = (
    (
        r"(?:waiting|pending|parked|blocked)(?: (?:on|for))?(?: (?:me|my (?:review|approval)))?"
        r"|needs?(?: (?:me|my))?(?: (?:review|approval|attention))?|to review|in review",
        Counted.WAITING,
    ),
    (r"rejected|rejections?|turned (?:me )?down|declined", Counted.REJECTED),
    (r"interviews?|interviewing", Counted.INTERVIEW),
    (r"offers?", Counted.OFFER),
    (r"assessments?|coding (?:tests?|challenges?)", Counted.ASSESSMENT),
    (r"heard back|repl(?:y|ies|ied)|responded|responses?|answered", Counted.HEARD_BACK),
    (
        r"(?:failed|failing|errored|went wrong)(?: (?:and|or) (?:did not go|never went) through)?",
        Counted.FAILED,
    ),
    (
        r"(?:not|never)(?: yet)?(?: been| actually)? (?:submit(?:ted)?|sent|send|gone out)"
        r"(?: (?:out|off|in))?(?: yet)?|unsent",
        Counted.NOT_SENT,
    ),
    (r"in progress|running|queued|in the queue|under ?way", Counted.IN_PROGRESS),
    (r"appl(?:y|ied)|submit(?:ted)?|sent(?: (?:out|off|in))?|send", Counted.SUBMITTED),
)
_REST = words(
    """
    how many what what's is are the a an number total count of jobs job roles role
    positions position postings openings applications application have has had did do
    does i my me i've we our applying make made put for to from in on so far now all any
    there been be were was altogether overall already currently file ever get got gotten
    that which with by tell give show it at
    """
)
_ASKS = re.compile(r"\b(?:how many|number|total|count)\b")
#: The owner speaking of their own: without it, "how many offers" is about postings.
_OWN = re.compile(r"\b(?:my|have i|did i|do i|i have|i've|i did|i|applications?|rejections?)\b")


def read_own_count(question: str) -> OwnCount | None:
    """ "How many have I applied to?", "how many of my applications were rejected?"."""
    text = plain(question)
    if not _ASKS.search(text) or not _OWN.search(text):
        return None
    text = re.sub(r"\bapps\b", "applications", text)
    about = r"applications?|appl(?:y|ied)|submitted|sent|rejections?|did i get|have i (?:had|got)"
    if not re.search(rf"\b(?:{about})\b", text):
        return None
    window = None
    if match := re.search(rf"\b(?:{PERIOD})\b", text):
        window = period(match[0])
        text = f"{text[: match.start()]} {text[match.end() :]}"
    counted = Counted.ALL
    for pattern, kind in _KINDS:
        whole = rf"\b(?:{pattern})\b"
        if re.search(whole, text):
            text, counted = re.sub(whole, " ", text), kind
            break
    # "Submitted applications that failed" says two things; the first one decided.
    text = re.sub(rf"\b(?:{_KINDS[-1][0]})\b", " ", text)
    left = [word for word in re.findall(r"[a-z0-9'+#.]+", text) if word not in _REST]
    title = " ".join(left)
    # The words have to stand together before "jobs", as asked: "for data analyst jobs".
    before = r"(?:how many|number of|for|to|the|an?|any|my) "
    asked = re.search(rf"\b{before}{re.escape(title)} {POSTINGS}\b", plain(question))
    is_job = asked and (exact_role(title) or is_title(title))
    if title and not (is_job and {"and", "or"}.isdisjoint(left)):
        return None
    return OwnCount(counted, window, singular(title) if title else None)


def own_count_of(form: CountForm, question: str) -> OwnCount | None:
    """The same count, from the status the chat's model chose for wording not read above.

    The period comes from the owner's words. A job, an employer or any other limit is
    not applied here, so a form that holds one is not counted.
    """
    text = plain(question)
    is_narrower = form.cannot_hold or form.jobs != Jobs() or form.compared_with
    if is_narrower or not _OWN.search(text) or form.status not in set(Counted):
        return None
    match = re.search(rf"\b(?:{PERIOD})\b", text)
    return OwnCount(Counted(form.status), period(match[0]) if match else None)


_OUTCOMES = {
    Counted.REJECTED: Outcome.REJECTED,
    Counted.INTERVIEW: Outcome.INTERVIEW,
    Counted.OFFER: Outcome.OFFER,
    Counted.ASSESSMENT: Outcome.ASSESSMENT,
}
_SAID = {
    Counted.ALL: "",
    Counted.SUBMITTED: " submitted",
    Counted.NOT_SENT: " not sent",
    Counted.FAILED: " failed",
    Counted.IN_PROGRESS: " in progress",
    Counted.WAITING: " waiting on you",
    Counted.REJECTED: " rejected by the employer",
    Counted.INTERVIEW: " with an interview invitation",
    Counted.OFFER: " with an offer",
    Counted.ASSESSMENT: " with an assessment",
    Counted.HEARD_BACK: " with a reply from the employer",
}


#: Counted from what the employer answered, by the analytics page's own rule.
_FROM_REPLIES = frozenset({*_OUTCOMES, Counted.HEARD_BACK})


def _asked_for(kind: Counted, replies: list[EmployerReply]) -> list[EmployerReply]:
    """The replies that make an application one of this kind."""
    if kind is Counted.HEARD_BACK:
        return replies
    return [reply for reply in replies if reply.outcome == _OUTCOMES[kind].value]


def _is_counted(
    kind: Counted, status: str, reason: str | None, replies: list[EmployerReply]
) -> bool:
    if kind is Counted.ALL:
        return True
    if kind is Counted.WAITING:
        return needs_owner(status, reason) is not None
    if kind is Counted.IN_PROGRESS:
        return status in {ApplicationStatus.QUEUED, ApplicationStatus.RUNNING}
    if kind is Counted.NOT_SENT:
        return status != ApplicationStatus.SUBMITTED
    if kind in {Counted.SUBMITTED, Counted.FAILED}:
        return status == kind.value
    return bool(_asked_for(kind, replies))


async def own_count_answer(session: AsyncSession, asked: OwnCount) -> str:
    """The number asked for first, then every status it stands among."""
    rows = (
        await session.execute(
            select(
                Application.id,
                Application.status,
                Application.failure_reason,
                Application.created_at,
                Posting.title,
            ).outerjoin(Posting, Posting.id == Application.posting_id)
        )
    ).all()
    replies = await employer_replies(session) if asked.counted in _FROM_REPLIES else {}
    sent_at: dict[UUID, datetime] = {}
    if asked.window and asked.counted is Counted.SUBMITTED:
        events = await session.execute(
            select(ApplicationEvent.application_id, ApplicationEvent.at).where(
                ApplicationEvent.payload_json["to"].astext == ApplicationStatus.SUBMITTED.value
            )
        )
        sent_at = {application: at for application, at in events}
    start, end = window_bounds(asked.window, datetime.now(UTC)) if asked.window else (None, None)

    def dates(application: UUID, created_at: datetime) -> list[datetime]:
        if asked.counted is Counted.SUBMITTED:
            return [sent_at[application]] if application in sent_at else []
        if asked.counted in _FROM_REPLIES:
            answers = _asked_for(asked.counted, replies.get(application, []))
            return [answer.at for answer in answers if answer.at is not None]
        return [created_at]

    fitting = [
        row for row in rows if _is_counted(asked.counted, row[1], row[2], replies.get(row[0], []))
    ]
    untitled = sum(1 for row in fitting if row[4] is None) if asked.title else 0
    if asked.title:
        fitting = [row for row in fitting if row[4] and says_title(asked.title, row[4])]
    undated = 0
    if start is not None and end is not None:
        dated = [(row, dates(row[0], row[3])) for row in fitting]
        undated = sum(1 for _, found in dated if not found)
        fitting = [row for row, found in dated if any(start <= at < end for at in found)]
    number = len(fitting)
    noun = "application" if number == 1 else "applications"
    span = f" {asked.window}" if asked.window else ""
    if asked.window and asked.window[0].isdigit():
        span = f" in the last {asked.window}"
    started = " started" if asked.window and asked.counted is Counted.ALL else ""
    job = f" for jobs with “{asked.title}” in the title" if asked.title else ""
    lines = [f"{number:,} {noun}{job}{_SAID[asked.counted]}{started}{span}."]
    if untitled:
        lines.append(f"{untitled:,} more are for a job whose title is not stored.")
    if undated:
        lines.append(f"{undated:,} more have no date to place them by.")
    statuses: dict[str, int] = {}
    for row in rows:
        statuses[row[1]] = statuses.get(row[1], 0) + 1
    tally = ", ".join(
        f"{name.replace('_', ' ')} {many:,}" for name, many in sorted(statuses.items())
    )
    lines.append(
        f"All {len(rows):,} by status: {tally}." if rows else "No application has been started yet."
    )
    return "\n".join(lines)
