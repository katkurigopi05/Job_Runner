"""The versioned, text-only format for a saved practice."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import AwareDatetime, Field

from packages.interview.anyjob.contracts import CandidateTurn, Frozen, InterviewerTurn, JobSnapshot
from packages.interview.anyjob.judge import Report, Rubric
from packages.interview.anyjob.tutor import LessonSummary

if TYPE_CHECKING:
    from packages.interview.anyjob.sessions import Session


class CandidateExportTurn(CandidateTurn):
    speaker: Literal["candidate"] = "candidate"


class InterviewerExportTurn(InterviewerTurn):
    speaker: Literal["interviewer"] = "interviewer"
    revision: int = Field(ge=0)


ExportTurn = Annotated[CandidateExportTurn | InterviewerExportTurn, Field(discriminator="speaker")]


class QuotePosition(Frozen):
    """Zero-based criterion index and Unicode character offsets; end is exclusive."""

    criterion_index: int = Field(ge=0)
    answer_number: int = Field(ge=1)
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class Grading(Frozen):
    model: str
    prompt: str
    prompt_version: int


class Contains(Frozen):
    job: str = "The job you selected and the job details used in practice."
    spoken_words: str = "Your answers and the interviewer's replies as text."
    resume_lines: str | None = None
    audio: Literal[False] = False


class PracticeExport(Frozen):
    format: Literal["jobrunner.practice"] = "jobrunner.practice"
    version: Literal[1] = 1
    started_at: AwareDatetime
    ended_at: AwareDatetime | None
    job: JobSnapshot
    turns: tuple[ExportTurn, ...]
    rubric: Rubric | None
    report: Report | LessonSummary | None
    grading: Grading | None
    quote_positions: tuple[QuotePosition, ...]
    contains: Contains


def _quote_positions(report: Report, answers: list[CandidateTurn]) -> tuple[QuotePosition, ...]:
    positions = []
    for index, criterion in enumerate(report.criteria):
        for answer in answers:
            if criterion.answer_id is not None and str(answer.seq) != criterion.answer_id:
                continue
            start = answer.text.find(criterion.quote)
            if start >= 0:
                positions.append(
                    QuotePosition(
                        criterion_index=index,
                        answer_number=answer.seq,
                        start=start,
                        end=start + len(criterion.quote),
                    )
                )
                break
        else:
            raise ValueError(f"Report quote {index + 1} has no matching answer.")
    return tuple(positions)


def export_practice(
    session: Session, report: Report | LessonSummary | None = None
) -> PracticeExport:
    """`report` is for one that is saved before the session shows it."""
    turns: list[ExportTurn] = []
    answers: list[CandidateTurn] = []
    revision = session.opening_revision
    for turn in session.recorded_turns():
        if isinstance(turn, CandidateTurn):
            answers.append(turn)
            revision = turn.revision
            turns.append(CandidateExportTurn(seq=turn.seq, revision=revision, text=turn.text))
        else:
            turns.append(
                InterviewerExportTurn.model_validate({**turn.model_dump(), "revision": revision})
            )

    report = report or session.report
    return PracticeExport(
        started_at=session.started_on,
        ended_at=session.finished_on,
        job=session.snapshot,
        turns=tuple(turns),
        rubric=session.rubric,
        report=report,
        grading=session.grading,
        quote_positions=_quote_positions(report, answers) if isinstance(report, Report) else (),
        contains=Contains(
            resume_lines="Lines from the résumé used in practice."
            if session.snapshot.facts
            else None
        ),
    )


def load_export(data: str | bytes | bytearray) -> PracticeExport:
    """Load JSON for a saved practice, checking the version before its contents."""
    document = json.loads(data)
    if not isinstance(document, dict) or document.get("format") != "jobrunner.practice":
        raise ValueError("Expected a jobrunner.practice export.")
    version = document.get("version")
    if type(version) is not int or version != 1:
        raise ValueError(f"Unsupported practice export version {version!r}. Expected version 1.")
    return PracticeExport.model_validate(document)
