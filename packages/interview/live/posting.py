"""Questions from the job posting, asked of the owner's Kaggle notebook once, at start.

Only for a session started from an application (`application_id`) with remote
AI ticked (`remote_ai`). The posting's title and description are sent, and
nothing else (`engine.posting_questions`). The questions that pass the
follow-up validator are kept in the session's memory and join the plan,
résumé and project questions with source "posting". When the notebook does
not answer, or answers with nothing usable, the session uses the bank as
before. A failure to reach it also keeps the rest of the session local, as a
failed follow-up does.

No transaction stays open across the call. The memory is written under the
session's row lock, read fresh, so a `next` meanwhile keeps its own keys.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from time import perf_counter
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from packages.interview.live import engine, store
from packages.interview.live.contracts import InterviewType
from packages.interview.live.questions import BANK, PERSONAL_FIRST, Question, posting_questions

log = structlog.get_logger(__name__)

#: Session memory key: the posting was asked about, and the questions it gave.
_MEMORY_KEY = "posting_questions"


def asked(memory: Mapping[str, Any]) -> bool:
    return _MEMORY_KEY in memory


def questions_of(memory: Mapping[str, Any]) -> list[Question]:
    raw = memory.get(_MEMORY_KEY)
    texts = [t for t in raw if isinstance(t, str)] if isinstance(raw, list) else []
    return posting_questions(texts)


def _same(text: str) -> str:
    return " ".join(text.lower().split()).rstrip("?. ")


def merged(
    memory: Mapping[str, Any], interview_type: InterviewType, personal: list[Question]
) -> list[Question]:
    """The posting's questions joined to the plan, résumé and project questions.

    A posting question that repeats one of those, or a bank question of this
    type, is dropped. They come first, except in a project deep dive, where
    the owner's projects lead.
    """
    taken = {_same(q.text) for q in (*personal, *BANK[interview_type])}
    fresh = [q for q in questions_of(memory) if _same(q.text) not in taken]
    return [*personal, *fresh] if interview_type in PERSONAL_FIRST else [*fresh, *personal]


async def prepare(db: AsyncSession, session_id: uuid.UUID) -> None:
    """Ask the notebook for posting questions, once per session, when the session allows it."""
    row = await store.get_session(db, session_id)
    if row is None:
        return
    config = store.config_of(row)
    if not config.remote_ai or config.application_id is None or asked(row.memory or {}):
        return
    if config.interview_type == "salary_negotiation":  # always local (§2.2)
        return
    posting = await store.posting_text(db, config.application_id)
    await db.commit()  # no transaction stays open across the remote call
    texts, kaggle_failed = await _ask(session_id, posting)
    row = await store.get_session(db, session_id, lock=True)
    if row is None or asked(row.memory or {}):
        await db.commit()
        return
    memory = {**(row.memory or {}), _MEMORY_KEY: list(texts)}
    row.memory = engine.remember_remote_down(memory) if kaggle_failed else memory
    await db.commit()


async def _ask(
    session_id: uuid.UUID, posting: tuple[str, str] | None
) -> tuple[tuple[str, ...], bool]:
    """The validated questions, and whether Kaggle failed to answer."""
    if posting is None:
        log.info("interview_live_posting_skipped", session_id=str(session_id), reason="no_text")
        return (), False
    started = perf_counter()
    try:
        texts = await engine.posting_questions(*posting)
    except engine.UnusableReply:
        log.warning("interview_live_posting_refused", session_id=str(session_id))
        return (), False
    except engine.REMOTE_FAILURES as exc:
        log.warning(
            "interview_live_posting_fallback", session_id=str(session_id), error=type(exc).__name__
        )
        return (), True
    log.info(
        "interview_live_posting_questions",
        session_id=str(session_id),
        kept=len(texts),
        sent_chars=len(posting[0]) + len(posting[1]),
        model_ms=round((perf_counter() - started) * 1000),
    )
    return texts, False
