"""The live interview's state machine, clock, choice of next turn and difficulty.

Readiness reads the local configuration and contacts nothing
(`kaggle_configuration`).

The clock counts active time only. `elapsed_s` is the time banked by earlier
pauses; while the session is active, now minus `active_since` is added. A
session whose time has run out is finished by the next request that looks
at it (`expire`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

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
from packages.interview.live.protected import doubtful_reason as doubtful_reason
from packages.interview.live.protected import flag_reason as flag_reason
from packages.interview.live.protected import shareable_question as shareable_question
from packages.interview.live.questions import (
    BANK,
    BANK_BY_KEY,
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

if TYPE_CHECKING:
    from packages.llm.provider import LLMProvider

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
#: Interview types whose every question asks what came of the work.
OUTCOME_TYPES: frozenset[InterviewType] = frozenset(
    {"behavioral", "project_deep_dive", "leadership"}
)

#: What leaves the machine when the owner ticks remote AI, shown before they can
#: (owner, 2026-12-15: no answer is sent during an interview).
REMOTE_DISCLOSURE = RemoteDisclosure(
    sends=(
        "the job posting's title and description, when the interview is started from an "
        "application",
    ),
    never_sends=(
        "your answers",
        "audio or video",
        "your résumé text, profile, plans or projects",
        "recruiter mail",
    ),
)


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
    practice: Sequence[Question] = (),
) -> Planned | None:
    """The closing under CLOSING_WINDOW_S, else a follow-up the rules call for, else a
    fresh question, else the closing. None once the closing has been asked.

    A practice session (`practice`, Wave 2) asks exactly those bank questions, in
    order, then the closing; follow-ups are still the local rules'."""
    if any(turn.kind == "closing" for turn in history):
        return None
    index = sum(1 for turn in history if turn.kind == "question")
    if remaining_s < CLOSING_WINDOW_S:
        return _closing(interviewer, level, index)
    last = history[-1] if history else None
    if last is not None and last.kind == "question" and last.answer is not None:
        style, _plain = turn_meta(memory, last.seq) or ("concept", "")
        practiced = BANK_BY_KEY.get(last.question_key) if practice else None
        outcome = asks_for_an_outcome(style, practiced[0] if practiced else interview_type)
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
            )
    if practice:
        choice: Choice | None = (
            Choice(question=practice[index], repeat=False) if index < len(practice) else None
        )
    else:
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


def practice_of(memory: Mapping[str, Any]) -> tuple[Question, ...]:
    """A practice session's bank questions, in the order the owner picked them."""
    keys = memory.get("practice", [])
    return tuple(BANK_BY_KEY[key][1] for key in keys if key in BANK_BY_KEY)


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
# Remote AI: the posting's questions, only with the owner's consent
# --------------------------------------------------------------------------


def kaggle_provider() -> LLMProvider:
    """The owner's Kaggle notebook, audited as this feature. Raises LLMError when unset."""
    from packages.llm.kaggle import KaggleProvider

    return KaggleProvider(audit_task=AUDIT_TASK)


def kaggle_configuration() -> str:
    """`unconfigured`, or `unchecked`: read from the local connection file only.

    Reachability is learned by the first remote follow-up of a session that
    opted in, never by readiness: opening a screen contacts nothing.
    """
    from packages.llm.kaggle import connection_path, read_connection
    from packages.llm.provider import LLMError

    try:
        read_connection(connection_path())
    except LLMError:
        return "unconfigured"
    return "unchecked"
