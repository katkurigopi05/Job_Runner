"""Shared contract for the live mock interview (Wave 1, 2026-12-15).

The lead owns this file. Agents build against it and do not change it; a change
they need goes to the lead, who changes it here and tells every agent. The API
shapes below are mirrored by hand in `apps/web/src/lib/interview-live.ts`.

What it fixes in place:

- The session's coarse state, kept on the server (`SessionState`), and the
  browser's conversation phase (`Phase`), kept in the client and saved in the
  checkpoint only so that a refreshed page can recover.
- The request and response models of `/interview/live/*`
  (`docs/implementation/LIVE_INTERVIEW_CONTRACT.md` lists the routes).
- The streaming transcriber's interface (`StreamingTranscriber`): the speech
  agent implements it in `packages/interview/live/speech.py`, and the engine
  calls it through `get_transcriber`, a FastAPI dependency that tests override.

Privacy, by construction: raw audio exists only in the transcriber's memory
until `finalize` or `discard`, and no model here has a field for audio or video.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from packages.interview.coach_schema import VolumeLabel

InterviewType = Literal[
    "recruiter_screen",
    "hr",
    "behavioral",
    "technical",
    "hiring_manager",
    "system_design",
    "project_deep_dive",
    "leadership",
    "final_round",
    "salary_negotiation",
]
Difficulty = Literal["easy", "medium", "hard", "adaptive"]
Interviewer = Literal["friendly", "neutral", "challenging"]
#: Practice only. The page kept beside a real interview is `packages/interview/companion`,
#: with its own routes and tables. It outlines answers from the owner's own records.
Mode = Literal["mock", "guided"]
FeedbackMode = Literal["off", "minimal", "guided", "detailed"]

#: The server's coarse state. Transitions (anything else is `invalid_state`):
#:   created -> active (start); active -> paused (pause); paused -> active
#:   (resume); active|paused -> completed (finish, or time ran out).
#: Every action is idempotent: starting an active session returns it unchanged.
SessionState = Literal["created", "active", "paused", "completed"]
SessionAction = Literal["start", "pause", "resume", "finish"]

#: The browser's conversation phase. Saved in the checkpoint for recovery only.
Phase = Literal[
    "IDLE",
    "PREPARING",
    "SPEAKING",
    "LISTENING",
    "TRANSCRIBING",
    "THINKING",
    "PAUSED",
    "RECOVERING",
    "COMPLETED",
]

#: Preset lengths in minutes; any whole number in [MIN, MAX] is accepted.
DURATION_PRESETS = (15, 30, 45, 60)
MIN_DURATION_MINUTES = 5
MAX_DURATION_MINUTES = 120

#: The audio the browser sends: mono, 16 kHz, signed 16-bit little-endian PCM.
SAMPLE_RATE = 16_000
#: One chunk's ceiling (about 65 s of audio). Larger bodies get `invalid_request`.
MAX_CHUNK_BYTES = 2 * 1024 * 1024
#: One answer's ceiling (10 minutes). Past it, `append` refuses more audio.
MAX_ANSWER_SECONDS = 600


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SessionCreate(_Model):
    interview_type: InterviewType
    difficulty: Difficulty = "adaptive"
    duration_minutes: int = Field(30, ge=MIN_DURATION_MINUTES, le=MAX_DURATION_MINUTES)
    interviewer: Interviewer = "neutral"
    mode: Mode = "mock"
    feedback: FeedbackMode = "minimal"
    application_id: uuid.UUID | None = None
    plan_id: uuid.UUID | None = None
    resume_id: uuid.UUID | None = None
    #: The owner's consent, for this session only, to send the job posting's
    #: title and description (employer text) to their Kaggle notebook, which
    #: writes questions from it. No answer text is sent during the interview:
    #: follow-ups are worded on this machine (owner, 2026-12-15). Reviewing
    #: answers afterwards is a separate, per-answer choice (ReviewRequest).
    remote_ai: bool = Field(default=False, strict=True)


class Word(_Model):
    word: str
    start: float = Field(ge=0)
    end: float = Field(ge=0)
    probability: float | None = Field(None, ge=0, le=1)


class DeliveryMetrics(_Model):
    """Measured from the audio and the transcript, never by a model."""

    duration_s: float = Field(ge=0)
    words: int = Field(ge=0)
    words_per_minute: float | None = None
    filler_count: int = Field(0, ge=0)
    fillers: dict[str, int] = Field(default_factory=dict)
    long_pauses: int = Field(0, ge=0)
    longest_pause_s: float | None = None
    repeated_phrases: list[str] = Field(default_factory=list)
    #: `coach_media.analyze_pcm_samples`'s label, as the Coach reports it.
    volume: VolumeLabel | None = None
    #: The share of samples at or above 0.985 of full scale: the same measure
    #: `analyze_pcm_samples` computes for its "clipping" label, exposed as a number.
    clipping_ratio: float | None = Field(None, ge=0, le=1)


#: The pace bands the Coach already uses (`coach_metrics.pace_status`).
Pace = Literal["slow", "good", "fast", "not_measured"]


class LiveDelivery(_Model):
    """Pace and fillers so far in the open answer, from the partial transcript.

    Sent with each partial transcript. Computed by `coach_metrics` on the server,
    so the browser never re-implements them.
    """

    words: int = Field(ge=0)
    words_per_minute: float | None = None
    pace: Pace = "not_measured"
    filler_count: int = Field(0, ge=0)
    fillers_per_100_words: float | None = None
    #: One fixed hint from a short list, or None. Never model text.
    hint: str | None = None


class PartialTranscript(_Model):
    answer_id: uuid.UUID
    #: The highest chunk number received so far.
    seq: int = Field(ge=0)
    #: Everything heard so far: stable_text plus a tail that may still change.
    text: str
    #: The prefix that will not change any more.
    stable_text: str
    audio_s: float = Field(ge=0)
    #: Wave 2 live coaching: pace and fillers so far (insight_contracts.LiveDelivery).
    #: None until the answer has enough words to measure.
    live: LiveDelivery | None = None


class FinalTranscript(_Model):
    text: str
    words: tuple[Word, ...] = ()
    metrics: DeliveryMetrics


class EvaluationNote(_Model):
    """One judgment about an answer, labelled by who made it."""

    #: measured: counted from audio or text. rules: code's reading of the
    #: transcript (e.g. STAR coverage). model: an AI's opinion, with consent only.
    source: Literal["measured", "rules", "model"]
    category: str
    status: Literal["pass", "warn", "flag", "not_measured"]
    detail: str


class InterviewerTurn(_Model):
    seq: int = Field(ge=0)
    kind: Literal["question", "followup", "closing"]
    question_key: str
    text: str
    topic: str
    difficulty: Literal["easy", "medium", "hard"]
    #: "posting" and "company": locally rendered using skills in stored postings.
    #: "model": a follow-up worded by the notebook.
    source: Literal["bank", "plan", "resume", "project", "model", "posting", "company"]
    created_at: datetime


class CandidateTurn(_Model):
    seq: int = Field(ge=0)
    answer_id: uuid.UUID
    #: The interviewer turn this answers.
    question_seq: int = Field(ge=0)
    text: str
    corrected: bool = False
    words: tuple[Word, ...] = ()
    metrics: DeliveryMetrics
    notes: tuple[EvaluationNote, ...] = ()
    created_at: datetime


class AnswerFinalize(_Model):
    question_seq: int = Field(ge=0)
    #: Text the owner typed instead of speaking, or as a correction of what was
    #: heard. When set and audio was received, the audio's metrics are kept.
    text: str | None = Field(None, max_length=20_000)


class TurnCorrection(_Model):
    text: str = Field(min_length=1, max_length=20_000)


class Checkpoint(_Model):
    """What a refreshed page needs to carry on where it was."""

    phase: Phase = "IDLE"
    #: The answer being recorded, so its buffered audio can be finalized or discarded.
    open_answer_id: uuid.UUID | None = None


class SessionView(_Model):
    id: uuid.UUID
    config: SessionCreate
    state: SessionState
    #: Seconds of active (unpaused) time used, and left.
    elapsed_s: float = Field(ge=0)
    remaining_s: float = Field(ge=0)
    current_difficulty: Literal["easy", "medium", "hard"]
    turns: tuple[InterviewerTurn | CandidateTurn, ...] = ()
    checkpoint: Checkpoint = Checkpoint()
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class SessionSummary(_Model):
    id: uuid.UUID
    interview_type: InterviewType
    state: SessionState
    questions: int = Field(ge=0)
    answers: int = Field(ge=0)
    duration_minutes: int
    elapsed_s: float = Field(ge=0)
    created_at: datetime
    finished_at: datetime | None = None


class SessionPage(_Model):
    items: tuple[SessionSummary, ...]
    next_cursor: str | None = None


class QuestionReport(_Model):
    question_seq: int
    question: str
    answer: str | None
    metrics: DeliveryMetrics | None
    notes: tuple[EvaluationNote, ...] = ()


class SessionReport(_Model):
    session_id: uuid.UUID
    questions: tuple[QuestionReport, ...]
    #: Totals over every answer, measured.
    totals: DeliveryMetrics | None
    #: Plain lines on what to practise next, each labelled by its source.
    next_steps: tuple[EvaluationNote, ...] = ()
    #: True when any note came from a model (the owner consented to remote AI).
    used_remote_ai: bool = False


class RemoteDisclosure(_Model):
    """Shown before the owner turns remote AI on: what would leave the machine."""

    #: "local" is the Ollama model on this machine (Wave 4 coding and design reviews).
    provider: Literal["kaggle", "local"] = "kaggle"
    sends: tuple[str, ...]
    never_sends: tuple[str, ...]


#: The categories a model-written note may carry. "outline" describes the
#: structure of a stronger answer and never adds a fact the answer lacks.
MODEL_NOTE_CATEGORIES: tuple[str, ...] = ("depth", "relevance", "answered", "outline")

#: Shown on the finished report before the owner asks Kaggle to review it.
#: Shown on the finished report before the owner asks Kaggle to review it.
#: Owner's decision (2026-12-15): the owner approves each answer. A filter
#: cannot reliably keep pay, visa or job-history answers local, so it only
#: pre-unticks them; the owner sees the exact text and ticks what may go.
REVIEW_DISCLOSURE = RemoteDisclosure(
    sends=(
        "only the answers you tick, exactly as shown",
        "the question each ticked answer replied to, when it is from the question bank",
    ),
    never_sends=(
        "answers you leave unticked",
        "audio or video",
        "questions built from your plans, résumé or project names",
        "résumé text, recruiter mail, profile answers or contact details",
    ),
)

#: Why the filter pre-unticked an answer.
FlagReason = Literal["pay", "work_authorization", "employment_history"]


class ReviewPreviewItem(_Model):
    """One answer, exactly as it would be sent if ticked. Built locally."""

    answer_id: uuid.UUID
    question_seq: int | None = None
    #: The question text that would be sent, or None when it stays local
    #: (a question built from a plan, a résumé or a project name).
    question: str | None
    #: The answer text that would be sent, verbatim: after the same local
    #: redaction (contact details masked) that the outbound call applies, so
    #: what the owner reads is exactly what leaves.
    answer: str
    #: Server-issued fingerprint of the exact outbound question and answer
    #: text. The owner's approval names it; a POST whose revision no longer
    #: matches (the answer was edited since the preview) is refused.
    revision: str
    #: True when the filter thinks the answer is about pay, work authorization
    #: or employment history: the screen shows it unticked, with the reason.
    flagged: bool
    flag_reason: FlagReason | None = None


class ReviewPreview(_Model):
    items: tuple[ReviewPreviewItem, ...]
    disclosure: RemoteDisclosure = REVIEW_DISCLOSURE


class ApprovedAnswer(_Model):
    """One ticked answer, bound to the exact text the owner previewed."""

    answer_id: uuid.UUID
    revision: str = Field(min_length=1, max_length=128)


class ReviewRequest(_Model):
    """Asks the owner's Kaggle notebook to review the answers the owner ticked.

    `consent` must be sent as true, and `answers` names exactly the answers
    the owner ticked on the preview, each with the revision it was shown at:
    nothing else in the session is sent. Repeated ids are refused.
    """

    consent: Literal[True]
    answers: tuple[ApprovedAnswer, ...] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _ids_are_unique(self) -> ReviewRequest:
        ids = [a.answer_id for a in self.answers]
        if len(ids) != len(set(ids)):
            raise ValueError("each answer may be approved once")
        return self


#: Why a ticked answer came back without model notes.
ReviewSkipReason = Literal["already_reviewed", "no_admissible_notes"]


class ReviewSkipped(_Model):
    answer_id: uuid.UUID
    reason: ReviewSkipReason


class ReviewResult(_Model):
    """What POST .../review returns: the report, and per answer what happened.

    The screen marks an answer done only when it is in `reviewed`; a skipped
    answer stays selectable (unless already_reviewed) with its reason shown.
    """

    report: SessionReport
    reviewed: tuple[uuid.UUID, ...]
    skipped: tuple[ReviewSkipped, ...] = ()


class Readiness(_Model):
    whisper_model: str
    whisper_loaded: bool
    ffmpeg: bool
    kaggle_state: str
    remote_available: bool
    disclosure: RemoteDisclosure
    review_disclosure: RemoteDisclosure = REVIEW_DISCLOSURE


class AnswerClosed(Exception):
    """Audio arrived for an answer already finalized or discarded (a late retry)."""


class StreamingTranscriber(Protocol):
    """Incremental local transcription. Synchronous: callers use `asyncio.to_thread`.

    An answer is keyed by its session *and* its answer id, so two sessions never
    share a buffer. Chunk numbers start at 0. A repeated chunk number is ignored
    (a retried upload is not heard twice), and a gap is allowed (a lost chunk is
    lost, not waited for). Raw audio is held in memory only.

    Lifecycle: an answer is open from its first chunk until a *successful*
    `finalize` or a `discard`, which drop its audio and close it. A closed key
    is remembered (bounded), so a late chunk for it raises `AnswerClosed` and
    never starts a new buffer; a retake uses a fresh answer id. A failed
    `finalize` (decoder error) raises, keeps the audio and leaves the answer
    open, so the same call can be retried. The model loads from local files
    only; when it is not installed, calls raise rather than download.
    """

    def append(
        self, session_id: uuid.UUID, answer_id: uuid.UUID, seq: int, pcm: bytes
    ) -> PartialTranscript: ...

    def finalize(self, session_id: uuid.UUID, answer_id: uuid.UUID) -> FinalTranscript | None:
        """The whole answer's transcript and metrics, or None if no audio arrived.

        Called again after a successful finalize it returns None: the engine
        keeps the persisted turn and answers from that.
        """
        ...

    def discard(self, session_id: uuid.UUID, answer_id: uuid.UUID) -> None: ...

    def ready(self) -> tuple[str, bool]:
        """The model's name, and whether it is loaded."""
        ...


def get_transcriber() -> StreamingTranscriber:
    """The process's transcriber: a FastAPI dependency, overridden in tests."""
    from packages.interview.live import speech

    return speech.get_transcriber()
