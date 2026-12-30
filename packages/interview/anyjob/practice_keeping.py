"""Saves a finished practice, unless the owner switched that off."""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

from packages.core.config import get_settings
from packages.core.storage import StorageBackend
from packages.interview.anyjob import practice_records
from packages.interview.anyjob.contracts import CandidateTurn
from packages.interview.anyjob.export import export_practice
from packages.interview.anyjob.judge import Report
from packages.interview.anyjob.practice_records import Chosen, PracticeRecord
from packages.interview.anyjob.tutor import LessonSummary

if TYPE_CHECKING:
    from packages.interview.anyjob.sessions import Session


def keep_practice(
    storage: StorageBackend, session: Session, report: Report | LessonSummary
) -> None:
    """A practice nobody answered in says nothing, so it is not saved."""
    has_answer = any(
        isinstance(turn, CandidateTurn) and turn.text.strip() for turn in session.recorded_turns()
    )
    if not has_answer or not get_settings().interview_keep_practices:
        return
    items = session.daily.items if session.daily else ()
    record = PracticeRecord(
        id=session.id,
        practice=export_practice(session, report),
        skills=session.role_map.skills if session.role_map else (),
        chosen=tuple(
            Chosen(skill=item.skill.skill.name, kind=item.kind, why=item.why) for item in items
        ),
    )
    # Its ID is the session's, so one that is there already is this practice.
    with suppress(FileExistsError):
        practice_records.keep(storage, record)
