"""The live interview's state machine, clock, choice of next turn and difficulty.

Pure apart from `remote_followup`, the only function that leaves the machine.
It runs only when the owner ticked remote AI for the session
(`SessionCreate.remote_ai`), never for an answer or question that touches a
§2.2 topic (`stays_local`), and sends what `REMOTE_DISCLOSURE` lists: the
answer's transcript, and the question only when it is the bank's wording or a
résumé section heading (`shareable_question`). What comes back is spoken only
if it is one genuine interviewer question (`allowed_followup`). Those three
checks live in `protected.py` and are re-exported here. Readiness reads the
local configuration and contacts nothing (`kaggle_configuration`).

The clock counts active time only. `elapsed_s` is the time banked by earlier
pauses; while the session is active, now minus `active_since` is added. A
session whose time has run out is finished by the next request that looks
at it (`expire`).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from packages.interview.live.contracts import (
    Difficulty,
    Interviewer,
    InterviewType,
    RemoteDisclosure,
    SessionAction,
    SessionState,
)
from packages.interview.live.notes import (
    SHORT_ANSWER_WORDS,
    StarPart,
    Verdict,
    star_parts,
    word_count,
)
from packages.interview.live.protected import allowed_followup as allowed_followup
from packages.interview.live.protected import shareable_question as shareable_question
from packages.interview.live.protected import stays_local as stays_local
from packages.interview.live.questions import (
    BANK,
    CLOSING_KEY,
    LEVELS,
    PERSONAL_FIRST,
    Level,
    Question,
    Source,
    Style,
    closing_text,
    phrase_followup,
    phrase_question,
)
from packages.llm.audit import AuditUnavailable
from packages.llm.kaggle import KaggleProvider, connection_path, read_connection
from packages.llm.privacy import protect_provider
from packages.llm.provider import LLMError, LLMProvider
from packages.llm.quota import QuotaExceeded
from packages.llm.structured import StructuredOutputError, complete_structured

#: Under this many seconds left, `next` asks the closing question.
CLOSING_WINDOW_S = 90.0
#: Questions asked in this many earlier sessions of the same type are kept out.
RECENT_SESSIONS = 5
#: Where adaptive difficulty starts.
ADAPTIVE_START: Level = "medium"
#: Consecutive strong (or weak) answers before the difficulty steps.
STEP_AFTER = 2
#: The audit trail's name for this feature's remote calls.
AUDIT_TASK = "interview_live"
#: How long a remote follow-up may take before the local template asks instead.
REMOTE_TIMEOUT_S = 20.0
#: The most of a transcript a remote follow-up sends.
MAX_REMOTE_ANSWER_CHARS = 4000
MAX_REMOTE_QUESTION_CHARS = 600
REMOTE_MAX_TOKENS = 200
#: Questions written from the posting: how many are kept, and how much is sent.
MAX_POSTING_QUESTIONS = 3
MAX_POSTING_TITLE_CHARS = 300
MAX_POSTING_DESCRIPTION_CHARS = 8000
POSTING_MAX_TOKENS = 400
#: Interview types whose every question asks what came of the work.
OUTCOME_TYPES: frozenset[InterviewType] = frozenset(
    {"behavioral", "project_deep_dive", "leadership"}
)

#: What leaves the machine when the owner ticks remote AI, shown before they can.
REMOTE_DISCLOSURE = RemoteDisclosure(
    sends=(
        "The transcript of your answer to the question just asked.",
        "That question's text, when it is one of the built-in questions or names a "
        "résumé section heading. A question built from your projects or a saved plan "
        "is not sent.",
        "The interviewer style you picked, and why a follow-up is asked "
        "(for example, that the answer was brief).",
        "The job posting's title and description, when the interview is started from an "
        "application: once, at the start, to write up to three questions from it.",
    ),
    never_sends=(
        "Audio or video.",
        "Your résumé text, profile or projects.",
        "Anything from salary practice, and any answer or question that touches salary, "
        "work authorization, sponsorship or employment history: those follow-ups are "
        "asked by the local template.",
        "Recruiter mail.",
    ),
)

#: Remote failures that fall back to the local template, and keep the rest of the session local.
REMOTE_FAILURES = (LLMError, AuditUnavailable, QuotaExceeded, TimeoutError)


class UnusableReply(Exception):
    """Kaggle answered, but not with one plain interview question."""


class InvalidEdge(Exception):
    """An action the session's state does not allow."""


# --------------------------------------------------------------------------
# The state machine and the clock
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Clock:
    """The parts of a session that actions and time change."""

    state: SessionState
    elapsed_s: float
    active_since: datetime | None
    started_at: datetime | None
    finished_at: datetime | None


#: action -> (states it may start from, the state it leads to).
EDGES: Mapping[SessionAction, tuple[frozenset[SessionState], SessionState]] = {
    "start": (frozenset({"created"}), "active"),
    "pause": (frozenset({"active"}), "paused"),
    "resume": (frozenset({"paused"}), "active"),
    "finish": (frozenset({"active", "paused"}), "completed"),
}


def elapsed(clock: Clock, now: datetime) -> float:
    running = (now - clock.active_since).total_seconds() if clock.active_since else 0.0
    return clock.elapsed_s + max(0.0, running)


def remaining(clock: Clock, duration_minutes: int, now: datetime) -> float:
    return max(0.0, duration_minutes * 60.0 - elapsed(clock, now))


def act(clock: Clock, action: SessionAction, now: datetime) -> Clock:
    """The clock after `action`; the same clock when it is already in the target state."""
    sources, target = EDGES[action]
    if clock.state == target:
        return clock
    if clock.state not in sources:
        raise InvalidEdge(f"Cannot {action} a session that is {clock.state}.")
    if target == "active":
        return replace(clock, state="active", active_since=now, started_at=clock.started_at or now)
    return replace(
        clock,
        state=target,
        elapsed_s=elapsed(clock, now),
        active_since=None,
        finished_at=now if target == "completed" else clock.finished_at,
    )


def expire(clock: Clock, duration_minutes: int, now: datetime) -> Clock:
    """Finish an active session with no time left, its elapsed time capped at the length."""
    if clock.state != "active" or remaining(clock, duration_minutes, now) > 0:
        return clock
    return replace(
        clock,
        state="completed",
        elapsed_s=duration_minutes * 60.0,
        active_since=None,
        finished_at=now,
    )


def initial_level(difficulty: Difficulty) -> Level:
    return ADAPTIVE_START if difficulty == "adaptive" else difficulty


# --------------------------------------------------------------------------
# Adaptive difficulty
# --------------------------------------------------------------------------

#: The verdict of the last answers in a row, and how many.
Streak = tuple[Verdict, int]


def step_level(level: Level, streak: Streak, latest: Verdict) -> tuple[Level, Streak]:
    """Up a level after STEP_AFTER strong answers in a row, down after as many weak ones."""
    if latest == "neutral":
        return level, ("neutral", 0)
    count = streak[1] + 1 if streak[0] == latest else 1
    if count < STEP_AFTER:
        return level, (latest, count)
    index = LEVELS.index(level) + (1 if latest == "strong" else -1)
    return LEVELS[max(0, min(len(LEVELS) - 1, index))], ("neutral", 0)


# --------------------------------------------------------------------------
# Follow-ups
# --------------------------------------------------------------------------

FollowupReason = Literal["short", "star", "result"]

_SHORT_TEMPLATES: Mapping[Style, str] = {
    "story": (
        "Can you take that further? Pick one concrete example and walk me through "
        "what you did, step by step."
    ),
    "design": (
        "Pick one decision in that design. What alternative did you consider, "
        "and what would make you switch?"
    ),
    "concept": "Can you make that concrete? Give me an example from your own work.",
    "conversation": "Say a little more: how would you put that to the person across the table?",
    "intro": "Could you expand on that? What's the one thing you'd want me to remember?",
}
_STAR_TEMPLATES: Mapping[str, str] = {
    "setting": (
        "Set the scene for me first: what was the situation, and what were you responsible for?"
    ),
    "action": "What did you do yourself? Walk me through the steps you took.",
    "both": "Set the scene for me, then tell me what you did yourself, step by step.",
}
_RESULT_TEMPLATE = (
    "How did it turn out? What changed because of what you did, and how did you know?"
)


@dataclass(frozen=True)
class Followup:
    reason: FollowupReason
    text: str


def asks_for_an_outcome(style: Style, interview_type: InterviewType) -> bool:
    """Whether a question wants to hear what came of the work.

    Every story does (a situational question in the bank is a story: "tell me
    about a time"), and so does every question of a type built on outcomes,
    except its opener and plain conversation.
    """
    if style == "story":
        return True
    return interview_type in OUTCOME_TYPES and style not in {"intro", "conversation"}


def _star_followup(found: Mapping[StarPart, bool]) -> Followup | None:
    """For a story: one whose setting or the candidate's own action is not heard."""
    missing_setting = not found["situation"] and not found["task"]
    if missing_setting and not found["action"]:
        return Followup("star", _STAR_TEMPLATES["both"])
    if not found["action"]:
        return Followup("star", _STAR_TEMPLATES["action"])
    if missing_setting:
        return Followup("star", _STAR_TEMPLATES["setting"])
    return None


def followup_for(style: Style, answer: str, *, asks_outcome: bool | None = None) -> Followup | None:
    """The rule-chosen follow-up an answer earns, or None.

    Short answers (under SHORT_ANSWER_WORDS) of any style; for a story, one
    whose situation, task or action is not heard; then, for a question that
    asks for an outcome (`asks_for_an_outcome`; a story unless told
    otherwise), one with no result.
    """
    if word_count(answer) < SHORT_ANSWER_WORDS:
        return Followup("short", _SHORT_TEMPLATES[style])
    found = star_parts(answer)
    if style == "story":
        star = _star_followup(found)
        if star is not None:
            return star
    wants_outcome = style == "story" if asks_outcome is None else asks_outcome
    if wants_outcome and not found["result"]:
        return Followup("result", _RESULT_TEMPLATE)
    return None


# --------------------------------------------------------------------------
# Choosing the next question
# --------------------------------------------------------------------------


def _distance(question: Question, level: Level) -> int:
    return abs(LEVELS.index(question.difficulty) - LEVELS.index(level))


def _closest(group: Sequence[Question], level: Level) -> Question:
    """Nearest the level, openers last, then in listed order."""
    ranked = sorted(
        enumerate(group),
        key=lambda item: (item[1].style == "intro", _distance(item[1], level), item[0]),
    )
    return ranked[0][1]


def _pick(
    personal: Sequence[Question],
    bank: Sequence[Question],
    excluded: frozenset[str],
    level: Level,
    index: int,
    personal_first: bool,
) -> Question | None:
    fresh_personal = [q for q in personal if q.key not in excluded]
    fresh_bank = [q for q in bank if q.key not in excluded]
    if index == 0 and not personal_first:
        opener = next((q for q in fresh_bank if q.style == "intro"), None)
        if opener is not None:
            return opener
    personal_turn = personal_first or index % 2 == 1
    for group in (fresh_personal, fresh_bank) if personal_turn else (fresh_bank, fresh_personal):
        if group:
            return _closest(group, level)
    return None


@dataclass(frozen=True)
class Choice:
    """The next question, and whether a recent session asked it (the bank ran out)."""

    question: Question
    repeat: bool = False


def _least_recent(
    candidates: Sequence[Question], recent: Sequence[str], level: Level, index: int
) -> Question | None:
    """The question asked longest ago: an opener first only at the start, then by level."""
    if not candidates:
        return None
    age = {key: rank for rank, key in enumerate(recent)}
    if index == 0 and any(q.style == "intro" for q in candidates):
        candidates = [q for q in candidates if q.style == "intro"]
    ranked = sorted(
        enumerate(candidates),
        key=lambda item: (
            item[1].style == "intro",
            -age.get(item[1].key, len(recent)),
            _distance(item[1], level),
            item[0],
        ),
    )
    return ranked[0][1]


def choose_question(
    *,
    personal: Sequence[Question],
    bank: Sequence[Question],
    asked: frozenset[str],
    recent: Sequence[str],
    level: Level,
    index: int,
    personal_first: bool,
) -> Choice | None:
    """A fresh question: never one asked this session, nor one the last
    RECENT_SESSIONS sessions asked. When those are spent, the least recently
    asked of the rest, marked a repeat. `recent` lists keys newest first."""
    fresh = _pick(personal, bank, asked | frozenset(recent), level, index, personal_first)
    if fresh is not None:
        return Choice(fresh)
    unasked = [q for q in (*personal, *bank) if q.key not in asked]
    repeat = _least_recent(unasked, recent, level, index)
    return Choice(repeat, repeat=True) if repeat is not None else None


# --------------------------------------------------------------------------
# Planning the next interviewer turn
# --------------------------------------------------------------------------

TurnKind = Literal["question", "followup", "closing"]


@dataclass(frozen=True)
class AskedTurn:
    """A past interviewer turn as the planner sees it, with the answer's text if any."""

    seq: int
    kind: TurnKind
    question_key: str
    topic: str
    difficulty: Level
    answer: str | None


@dataclass(frozen=True)
class Planned:
    """The next interviewer turn, before it is worded for the interviewer."""

    kind: TurnKind
    question_key: str
    #: The question without the interviewer's opener or transition.
    plain: str
    topic: str
    difficulty: Level
    source: Source
    style: Style
    #: How many main questions came before this one.
    index: int
    question: Question | None = None
    #: The question was asked in a recent session: the bank had nothing fresh left.
    repeat: bool = False
    followup: Followup | None = None
    #: For a follow-up: the question it follows (its key and plain text) and the answer.
    parent_key: str = ""
    parent_question: str = ""
    parent_answer: str = ""


def _closing(interviewer: Interviewer, level: Level, index: int) -> Planned:
    return Planned(
        kind="closing",
        question_key=CLOSING_KEY,
        plain=closing_text(interviewer),
        topic="closing",
        difficulty=level,
        source="bank",
        style="conversation",
        index=index,
    )


def plan_next(
    *,
    interview_type: InterviewType,
    interviewer: Interviewer,
    history: Sequence[AskedTurn],
    memory: Mapping[str, Any],
    remaining_s: float,
    level: Level,
    personal: Sequence[Question],
    recent: Sequence[str],
) -> Planned | None:
    """The closing under CLOSING_WINDOW_S, else a follow-up the rules call for, else a
    fresh question, else the closing. None once the closing has been asked."""
    if any(turn.kind == "closing" for turn in history):
        return None
    index = sum(1 for turn in history if turn.kind == "question")
    if remaining_s < CLOSING_WINDOW_S:
        return _closing(interviewer, level, index)
    last = history[-1] if history else None
    if last is not None and last.kind == "question" and last.answer is not None:
        style, plain = turn_meta(memory, last.seq) or ("concept", "")
        outcome = asks_for_an_outcome(style, interview_type)
        followup = followup_for(style, last.answer, asks_outcome=outcome)
        if followup is not None:
            return Planned(
                kind="followup",
                question_key=f"{last.question_key}:followup",
                plain=followup.text,
                topic=last.topic,
                difficulty=last.difficulty,
                source="bank",
                style=style,
                index=index,
                followup=followup,
                parent_key=last.question_key,
                parent_question=plain,
                parent_answer=last.answer,
            )
    choice = choose_question(
        personal=personal,
        bank=BANK[interview_type],
        asked=frozenset(memory.get("asked", [])),
        recent=recent,
        level=level,
        index=index,
        personal_first=interview_type in PERSONAL_FIRST,
    )
    if choice is None:
        return _closing(interviewer, level, index)
    question = choice.question
    return Planned(
        kind="question",
        question_key=question.key,
        plain=question.text,
        topic=question.topic,
        difficulty=question.difficulty,
        source=question.source,
        style=question.style,
        index=index,
        question=question,
        repeat=choice.repeat,
    )


def spoken(planned: Planned, interviewer: Interviewer, text: str | None = None) -> str:
    """What the interviewer says: the planned question, or `text` in its place, worded."""
    body = text or planned.plain
    if planned.kind == "question":
        return phrase_question(interviewer, body, planned.index)
    if planned.kind == "followup":
        return phrase_followup(interviewer, body)
    return body


# --------------------------------------------------------------------------
# Session memory: what was asked, as plain JSON
# --------------------------------------------------------------------------


def remember_question(
    memory: Mapping[str, Any], seq: int, question: Question, style: Style
) -> dict[str, Any]:
    """A new memory with `question` recorded as asked at `seq`."""
    asked = [*memory.get("asked", []), question.key]
    topics = {**memory.get("topics", {})}
    topics[question.topic] = int(topics.get(question.topic, 0)) + 1
    turns = {**memory.get("turns", {}), str(seq): {"style": style, "question": question.text}}
    return {
        **memory,
        "asked": asked,
        "topics": topics,
        "turns": turns,
        "summary": summarize(topics, len(asked)),
    }


def remember_turn(
    memory: Mapping[str, Any], seq: int, style: Style, question_text: str
) -> dict[str, Any]:
    """A new memory with a follow-up or closing turn's style and plain question at `seq`."""
    turns = {**memory.get("turns", {}), str(seq): {"style": style, "question": question_text}}
    return {**memory, "turns": turns}


def remember_streak(memory: Mapping[str, Any], streak: Streak) -> dict[str, Any]:
    return {**memory, "streak": [streak[0], streak[1]]}


def streak_of(memory: Mapping[str, Any]) -> Streak:
    raw = memory.get("streak")
    if isinstance(raw, list) and len(raw) == 2 and raw[0] in {"strong", "weak", "neutral"}:
        return raw[0], int(raw[1])
    return "neutral", 0


def turn_meta(memory: Mapping[str, Any], seq: int) -> tuple[Style, str] | None:
    raw = memory.get("turns", {}).get(str(seq))
    if not isinstance(raw, Mapping):
        return None
    return raw.get("style", "concept"), str(raw.get("question", ""))


def summarize(topics: Mapping[str, int], asked: int) -> str:
    """A short running summary: counts and topics, never what was said."""
    covered = ", ".join(sorted(topics)[:8])
    return f"{asked} questions asked. Topics: {covered or 'none yet'}."


# --------------------------------------------------------------------------
# Remote AI: only with the owner's consent, and never for a §2.2 topic
# --------------------------------------------------------------------------

_REMOTE_SYSTEM = (
    "You are the interviewer in a mock job interview. Ask exactly one short follow-up "
    "question about the candidate's answer, in at most 25 words. Begin it with What, How, "
    "Why, When, Which, Who, Tell me, Walk me through, or Can, Could or Would you. Write "
    "one plain clause, with no commas, dashes or dates. Do not praise or give feedback, do "
    "not restate or assume anything about the candidate (their role, experience or "
    "employer), and do not ask about pay, work authorization, sponsorship or past employers."
)

#: Session memory key: Kaggle failed once, so the rest of the session asks locally.
_REMOTE_DOWN = "remote_down"


def remote_down(memory: Mapping[str, Any]) -> bool:
    return bool(memory.get(_REMOTE_DOWN))


def remember_remote_down(memory: Mapping[str, Any]) -> dict[str, Any]:
    return {**memory, _REMOTE_DOWN: True}


class RemoteFollowup(BaseModel):
    #: Bounded loosely here; `allowed_followup` decides what may be spoken.
    question: str = Field(max_length=2000)


def kaggle_provider() -> LLMProvider:
    """The owner's Kaggle notebook, audited as this feature. Raises LLMError when unset."""
    return KaggleProvider(audit_task=AUDIT_TASK)


async def remote_followup(
    question: str | None, answer: str, reason: FollowupReason, interviewer: Interviewer
) -> str:
    """One follow-up from Kaggle, sending the answer and, when given, the question.

    The caller has already checked `stays_local` and `shareable_question`, so
    nothing here decides what may leave. Raises one of REMOTE_FAILURES when
    Kaggle does not answer, and UnusableReply when its answer is not one plain
    question; the caller falls back to the local template either way.
    """
    provider = protect_provider(kaggle_provider())
    focus = {
        "short": "the answer was brief",
        "star": "the situation or the candidate's own actions were unclear",
        "result": "the outcome was not stated",
    }[reason]
    sent: dict[str, str] = {"interviewer_style": interviewer, "focus": focus}
    if question is not None:
        sent["question"] = question[:MAX_REMOTE_QUESTION_CHARS]
    sent["answer"] = answer[:MAX_REMOTE_ANSWER_CHARS]
    try:
        async with asyncio.timeout(REMOTE_TIMEOUT_S):
            result = await complete_structured(
                provider,
                json.dumps(sent, ensure_ascii=False),
                RemoteFollowup,
                system=_REMOTE_SYSTEM,
                max_retries=0,
                max_tokens=REMOTE_MAX_TOKENS,
            )
    except StructuredOutputError:
        raise UnusableReply("not one question") from None
    reply = " ".join(result.question.split())
    if not allowed_followup(reply):
        raise UnusableReply("not one plain question")
    return reply


_POSTING_SYSTEM = (
    "You are preparing a mock job interview from a job posting. Write up to three "
    "interview questions about the work this posting describes. Each must be one short "
    "question of at most 25 words, beginning with What, How, Why, When, Which, Who, Tell "
    "me, Walk me through, or Can, Could or Would you, in one plain clause with no commas, "
    "dashes or dates. Do not assume anything about the candidate, and never ask about "
    "pay, salary, benefits, work authorization, visas, sponsorship or past employers, "
    "even when the posting mentions them."
)


class PostingQuestions(BaseModel):
    #: Bounded loosely here; `allowed_followup` decides what may be asked.
    questions: list[str] = Field(max_length=10)


async def posting_questions(title: str, description: str) -> tuple[str, ...]:
    """Up to MAX_POSTING_QUESTIONS questions from the posting's title and description.

    Sends those two fields and nothing else: no résumé, plan, profile or
    answer. Each question must pass `allowed_followup`, which refuses one
    about pay, sponsorship or work authorization even when the posting
    mentions them. Raises one of REMOTE_FAILURES when Kaggle does not answer,
    and UnusableReply when its answer is malformed or holds no usable
    question; the caller falls back to the bank either way.
    """
    provider = protect_provider(kaggle_provider())
    sent = {
        "title": " ".join(title.split())[:MAX_POSTING_TITLE_CHARS],
        "description": description[:MAX_POSTING_DESCRIPTION_CHARS],
    }
    try:
        async with asyncio.timeout(REMOTE_TIMEOUT_S):
            result = await complete_structured(
                provider,
                json.dumps(sent, ensure_ascii=False),
                PostingQuestions,
                system=_POSTING_SYSTEM,
                max_retries=0,
                max_tokens=POSTING_MAX_TOKENS,
            )
    except StructuredOutputError:
        raise UnusableReply("not a list of questions") from None
    kept = dict.fromkeys(
        line for line in (" ".join(q.split()) for q in result.questions) if allowed_followup(line)
    )
    if not kept:
        raise UnusableReply("no usable question")
    return tuple(kept)[:MAX_POSTING_QUESTIONS]


def kaggle_configuration() -> str:
    """`unconfigured`, or `unchecked`: read from the local connection file only.

    Reachability is learned by the first remote follow-up of a session that
    opted in, never by readiness: opening a screen contacts nothing.
    """
    try:
        read_connection(connection_path())
    except LLMError:
        return "unconfigured"
    return "unchecked"
