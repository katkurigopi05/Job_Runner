"""A finished, invented practice that can be played offline."""

from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, ValidationError, model_validator

from packages.interview.anyjob.contracts import CandidateTurn, Frozen, InterviewerTurn, JobSnapshot
from packages.interview.anyjob.judge import Report, is_answer_quote

EXAMPLE_PATH = Path(__file__).resolve().parents[3] / "seeds" / "anyjob_example.json"


class InterviewerExampleTurn(Frozen):
    speaker: Literal["interviewer"] = "interviewer"
    turn: InterviewerTurn


class CandidateExampleTurn(Frozen):
    speaker: Literal["candidate"] = "candidate"
    turn: CandidateTurn


ExampleTurn = Annotated[
    InterviewerExampleTurn | CandidateExampleTurn, Field(discriminator="speaker")
]


class Example(Frozen):
    version: Literal[1]
    is_invented: Literal[True]
    job: JobSnapshot
    turns: tuple[ExampleTurn, ...] = Field(min_length=1)
    report: Report

    @model_validator(mode="after")
    def _check_playback(self) -> Self:
        if self.job.basis not in ("pasted", "title_only") or self.job.facts:
            raise ValueError("Use an invented job with no résumé facts.")
        if self.job.mode != "interview" or self.report.state not in ("ready", "not_enough"):
            raise ValueError("Use a finished interview with a completed report.")

        snapshot_id = self.job.id
        answers = []
        for index, spoken in enumerate(self.turns):
            turn = spoken.turn
            is_candidate = isinstance(turn, CandidateTurn)
            if is_candidate != bool(index % 2) or turn.seq != (index + 1) // 2:
                raise ValueError(f"Invalid turn order at turn {index + 1}.")
            if isinstance(turn, CandidateTurn):
                answers.append(turn.text)
                continue
            if turn.snapshot_id != snapshot_id:
                raise ValueError(f"Interviewer turn {turn.seq} belongs to another job.")
            if turn.because and (not answers or not is_answer_quote(turn.because, answers[-1])):
                raise ValueError(f"Interviewer turn {turn.seq} has a because outside its answer.")

        for criterion in self.report.criteria:
            if not any(is_answer_quote(criterion.quote, answer) for answer in answers):
                raise ValueError(f"Report quote for {criterion.skill} does not occur in an answer.")
        return self


class ExampleLoadError(ValueError):
    """The example could not be read or validated."""


class ExampleNotFound(ExampleLoadError):
    """There is no example at the requested path."""


def load(path: Path) -> Example:
    try:
        return Example.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        raise ExampleNotFound(f"Example file {path} was not found.") from None
    except OSError as exc:
        raise ExampleLoadError(f"Could not read example file {path}: {exc.strerror}") from None
    except ValidationError as exc:
        issues = "; ".join(
            f"{'.'.join(map(str, error['loc'])) or 'example'}: {error['msg']}"
            for error in exc.errors(include_input=False, include_url=False)
        )
        raise ExampleLoadError(f"Invalid example file {path}: {issues}") from None
