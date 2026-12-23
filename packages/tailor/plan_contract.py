"""The shapes a résumé plan and a one-line edit pass between modules.

Types only. Every claim points at an `InsightSource`, the reference the review
screen already uses, so a plan, a proposal and the saved version name their
evidence the same way.
"""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from packages.tailor.insights import GuardMode, InsightSource
from packages.tailor.studio import RoleTrack
from packages.tailor.targeted import Status

PLAN_VERSION = 2
TOP_NEEDS = 3
MAX_PROJECTS = 3
MAX_INSTRUCTION = 300


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Need(_Frozen):
    """One thing the posting asks for, and what the résumé has for it."""

    #: As the posting writes it.
    term: str
    required: bool
    status: Status
    #: Empty for a gap, and only then.
    sources: tuple[InsightSource, ...] = ()
    #: The other choices when the posting takes any one of several ("Python or
    #: Go"). One of them backed meets the need, and the rest are not gaps.
    or_any: tuple[str, ...] = ()


class PlacedLine(_Frozen):
    """A résumé line the first page should lead with, word for word, without its list mark."""

    line_id: str
    section: str
    text: str
    serves: tuple[str, ...]


class RelevantProject(_Frozen):
    """A project of the owner's that backs something the posting asks for."""

    name: str
    #: The needs it backs, as the posting writes them.
    serves: tuple[str, ...] = Field(min_length=1)
    #: Where the first of them was found.
    source: InsightSource


class DocumentPlan(_Frozen):
    """What to put first for one posting, before any word is changed.

    Read from what is stored. No model writes any of it, and `gaps` are never
    offered as something to add.
    """

    plan_version: int = PLAN_VERSION
    resume_id: uuid.UUID
    posting_id: uuid.UUID | None = None
    #: The posting text this was read from, so a changed posting is noticed.
    posting_sha256: str
    track: RoleTrack
    #: The kind of role the posting's title names, or None when it names none.
    role: str | None = None
    top_needs: tuple[Need, ...] = Field(max_length=TOP_NEEDS)
    #: What a recruiter may question, in the wording `recruiter.score` gives.
    concerns: tuple[str, ...] = ()
    lead_with: tuple[PlacedLine, ...] = ()
    projects: tuple[RelevantProject, ...] = Field(default=(), max_length=MAX_PROJECTS)
    gaps: tuple[str, ...] = ()
    #: What the posting or the résumé does not say, so nothing is assumed.
    unknowns: tuple[str, ...] = ()


class LineAsk(_Frozen):
    """The owner's request to change one line, and no other."""

    line_id: str
    #: What the screen shows now. A line that has moved on is refused.
    current: str = Field(min_length=1)
    instruction: str = Field(default="", max_length=MAX_INSTRUCTION)
    action: Literal["clearer", "shorter", "stronger", "add_term", "custom"]


class LineProposal(_Frozen):
    """One proposed line beside the original. Nothing is saved until accepted."""

    line_id: str
    original: str
    current: str
    #: None when no safe change was found: the current line stands.
    proposed: str | None
    reason: str
    sources: tuple[InsightSource, ...] = ()
    #: Said by the proposal and backed by nothing. Empty while the guard is on.
    unsupported: tuple[str, ...] = ()
    #: Figures, tools and names the proposal would drop. Always refused.
    lost: tuple[str, ...] = ()
    #: Every provider the line went to, in order: one that failed is in it too.
    sent_to: tuple[str, ...] = ()
    guard: GuardMode
