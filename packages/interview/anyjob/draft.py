"""A reply while it is still being written, and what a reloaded page is given back."""

from __future__ import annotations

from dataclasses import dataclass, field

from pydantic import BaseModel

from packages.interview.anyjob.contracts import (
    CandidateTurn,
    InterviewerTurn,
    JobSnapshot,
    SessionView,
)
from packages.interview.anyjob.interviewer import Reply
from packages.interview.anyjob.tutor_turn import TutorReply

MAX_TURN_CHARS = 1_200


class PendingReply(BaseModel):
    text: str
    partial: InterviewerTurn | None


class ResumeView(SessionView):
    opening_revision: int
    revision: int
    pending_reply: PendingReply | None


@dataclass
class Draft:
    answer: CandidateTurn | None
    #: Said by code before the model's first words. The model is never sent it.
    welcome: str = ""
    #: The answer as Qwen4 was sent it, after the round's notes.
    sent: str = ""
    reply: Reply | TutorReply = field(default_factory=Reply)
    turn: InterviewerTurn | None = None
    is_committed: bool = False
    prior: Draft | None = None

    @property
    def is_heard(self) -> bool:
        return bool(self.reply.spoken or self.welcome)

    def heard(self, snapshot: JobSnapshot, seq: int, answer: str) -> InterviewerTurn:
        """The turn with everything the person heard, the welcome included."""
        turn = self.reply.turn(snapshot, seq, answer)
        return turn.model_copy(update={"text": f"{self.welcome}{turn.text}"[:MAX_TURN_CHARS]})

    def heard_so_far(self, snapshot: JobSnapshot, seq: int, answer: str) -> InterviewerTurn:
        """The same for a reply that was cut, which may have been only the welcome."""
        if self.reply.spoken:
            return self.heard(snapshot, seq, answer)
        text = self.welcome.strip()
        return InterviewerTurn(snapshot_id=snapshot.id, seq=seq, move="open", text=text)
