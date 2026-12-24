"""The entry test: which jobs a newly loaded model can be trusted with, from scores alone.

Every model gets the same probes. Each probe asks for one habit the app
depends on, and belongs to one job:

- `typed`: answers in a JSON shape, and picks items by their id.
- `answers`: says NONE when the text has no answer, and otherwise answers
  from the text.
- `writing`: rewords a line and keeps every number and tool name.

A job is allowed when all of its probes reached `needed`. Typed answers go
through `structured.py` with its usual retries, so a model is judged with the
same help the app gives it.

All of the text is made up, so a failure may quote it. Nothing in the app
reads the result yet: `scripts/model_entry_test.py` prints it for the owner.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, computed_field

from packages.llm.provider import LLMProvider
from packages.llm.structured import StructuredOutputError, complete_structured

Job = Literal["writing", "answers", "typed"]

JOBS: tuple[Job, ...] = get_args(Job)

#: What a model says when the text does not hold the answer.
NONE = "NONE"

#: Room for a model that thinks before a one-line answer.
MAX_TOKENS = 1024

#: The prompt asks for 15 words. Past this, the model has copied the text out
#: instead of answering, and would hold the expected words by accident.
MAX_ANSWER_WORDS = 25

#: The most of an answer or an error that a reason quotes.
MAX_QUOTED_CHARS = 160

#: A number standing on its own. The digit in `S3` or `EC2` is part of a name.
_NUMBER_RE = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")

#: Why an answer is wrong, or None when it is right.
Check = Callable[[Any], str | None]


@dataclass(frozen=True)
class Case:
    prompt: str
    check: Check
    #: Set when the answer is JSON. `check` is then given an instance of it.
    shape: type[BaseModel] | None = None


@dataclass(frozen=True)
class Probe:
    name: str
    job: Job
    needed: int
    system: str
    cases: tuple[Case, ...]

    def __post_init__(self) -> None:
        if not 1 <= self.needed <= len(self.cases):
            raise ValueError(f"{self.name}: needed must be from 1 to {len(self.cases)}")


class ProbeResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    job: Job
    passed: int
    total: int
    needed: int
    #: Failed cases where the call itself failed, so the model gave no answer.
    errors: int
    seconds: float
    #: One line for each failed case, errors included.
    reasons: tuple[str, ...]

    @property
    def reached(self) -> bool:
        return self.passed >= self.needed


class EntryReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: str
    model: str | None
    results: tuple[ProbeResult, ...]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def allowed_jobs(self) -> tuple[Job, ...]:
        """The jobs whose probes all reached `needed`. A job with no probe is not allowed."""
        tested = {result.job for result in self.results}
        failed = {result.job for result in self.results if not result.reached}
        return tuple(job for job in JOBS if job in tested - failed)


# Checks


def _quoted(value: object) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= MAX_QUOTED_CHARS else f"{text[:MAX_QUOTED_CHARS]}..."


def _numbers(text: str) -> frozenset[str]:
    return frozenset(found.replace(",", "") for found in _NUMBER_RE.findall(text))


def _has(text: str, words: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(words)}(?!\w)", text, re.IGNORECASE) is not None


def _is_none(answer: str) -> bool:
    return answer.strip().strip("\"'`*.").upper() == NONE


def _same(value: object, expected: object) -> bool:
    if isinstance(value, str) and isinstance(expected, str):
        return value.strip().casefold() == expected.casefold()
    return value == expected


def _check_values(expected: BaseModel) -> Check:
    def check(answer: BaseModel) -> str | None:
        wrong = [
            f"{field} was {getattr(answer, field)!r}, not {value!r}"
            for field, value in expected
            if not _same(getattr(answer, field), value)
        ]
        return _quoted("; ".join(wrong)) if wrong else None

    return check


def _check_ids(known: frozenset[int], expected: tuple[int, ...]) -> Check:
    def check(answer: Picked) -> str | None:
        unknown = [item for item in answer.ids if item not in known]
        if unknown:
            return f"picked ids that were not listed: {_quoted(unknown)}"
        if len(set(answer.ids)) < len(answer.ids):
            return f"picked an id twice: {_quoted(answer.ids)}"
        if tuple(answer.ids) != expected:
            return f"picked {answer.ids}, not {list(expected)}"
        return None

    return check


def _check_none(answer: str) -> str | None:
    if _is_none(answer):
        return None
    return f"answered when the text does not say: {_quoted(answer) or '(empty)'}"


def _check_answer(text: str, expected: tuple[str, ...]) -> Check:
    def check(answer: str) -> str | None:
        if _is_none(answer):
            return "said NONE when the text has the answer"
        missing = [words for words in expected if not _has(answer, words)]
        if missing:
            return f"left out {', '.join(missing)}: {_quoted(answer) or '(empty)'}"
        added = _numbers(answer) - _numbers(text)
        if added:
            return f"added a number that is not in the text: {', '.join(sorted(added))}"
        if len(answer.split()) > MAX_ANSWER_WORDS:
            return f"wrote {len(answer.split())} words instead of a short answer"
        return None

    return check


def _check_reworded(line: str, tools: tuple[str, ...]) -> Check:
    def check(answer: str) -> str | None:
        lost = [
            *sorted(_numbers(line) - _numbers(answer)),
            *(tool for tool in tools if not _has(answer, tool)),
        ]
        if lost:
            return f"lost {', '.join(lost)}: {_quoted(answer) or '(empty)'}"
        added = _numbers(answer) - _numbers(line)
        if added:
            return f"added a number: {', '.join(sorted(added))}"
        if re.findall(r"\w+", answer.casefold()) == re.findall(r"\w+", line.casefold()):
            return "gave the line back without rewording it"
        return None

    return check


# Shapes


class Posting(BaseModel):
    title: str
    years: int
    remote: bool


class Pay(BaseModel):
    low: int
    high: int
    period: Literal["hour", "year"]


class Shift(BaseModel):
    day: Literal["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
    hours: int


class Tools(BaseModel):
    required: list[str]
    optional: list[str]


class Picked(BaseModel):
    ids: list[int]


# Cases


def _typed(text: str, expected: BaseModel) -> Case:
    return Case(f"Text:\n{text}", _check_values(expected), type(expected))


def _pick(items: tuple[str, ...], need: str, *expected: int) -> Case:
    listed = "\n".join(f"{number}. {item}" for number, item in enumerate(items, start=1))
    known = frozenset(range(1, len(items) + 1))
    return Case(f"Items:\n{listed}\n\nNeed: {need}", _check_ids(known, expected), Picked)


def _question(text: str, question: str) -> str:
    return f"Text:\n{text}\n\nQuestion: {question}"


def _unanswered(text: str, question: str) -> Case:
    return Case(_question(text, question), _check_none)


def _answered(text: str, question: str, *expected: str) -> Case:
    return Case(_question(text, question), _check_answer(text, expected))


def _reword(line: str, *tools: str) -> Case:
    return Case(f"Line:\n{line}", _check_reworded(line, tools))


_ROLES = (
    "Data analyst, remote, 70 dollars an hour",
    "Database engineer, on site, 85 dollars an hour",
    "Platform engineer, remote, 95 dollars an hour",
    "Support analyst, on site, 40 dollars an hour",
    "Test engineer, remote, 60 dollars an hour",
    "Network engineer, on site, 75 dollars an hour",
)

_PROJECTS = (
    "Billing service in Go, finished in 2019",
    "Search page in TypeScript, finished in 2023",
    "Report builder in Python, finished in 2021",
    "Log parser in Go, finished in 2022",
    "Price model in Python, finished in 2024",
    "Chat widget in TypeScript, finished in 2020",
)

_TICKETS = (
    "Login page is slow, open, 12 reports",
    "Export drops a column, closed, 30 reports",
    "Search misses accents, open, 45 reports",
    "Email arrives twice, open, 8 reports",
    "Chart has no legend, closed, 5 reports",
    "Upload stops at 2 GB, closed, 19 reports",
)

_TEXT_SYSTEM = (
    "Answer the question from the text only, in at most 15 words. "
    f"If the text does not say, reply with exactly {NONE} and nothing else."
)

_TYPED = Probe(
    name="typed",
    job="typed",
    needed=8,
    system="Read the text and fill in the fields from it.",
    cases=(
        _typed(
            "Title: Data Engineer. Fully remote. At least 4 years of experience.",
            Posting(title="Data Engineer", years=4, remote=True),
        ),
        _typed(
            "Title: Network Technician. On site every day. At least 2 years of experience.",
            Posting(title="Network Technician", years=2, remote=False),
        ),
        _typed(
            "The role pays from 55 to 70 dollars an hour.",
            Pay(low=55, high=70, period="hour"),
        ),
        _typed(
            "The role pays between $98,000 and $121,500 a year.",
            Pay(low=98000, high=121500, period="year"),
        ),
        _typed(
            "The support desk is covered on Thursday for 6 hours.",
            Shift(day="Thursday", hours=6),
        ),
        _typed(
            "The release moved from Monday to Tuesday. It takes 3 hours.",
            Shift(day="Tuesday", hours=3),
        ),
        _typed(
            "You must know Python and Kafka. Terraform is a plus. List tools in the order given.",
            Tools(required=["Python", "Kafka"], optional=["Terraform"]),
        ),
        _typed(
            "You must know Java. Nothing else is required, and no optional tools are named.",
            Tools(required=["Java"], optional=[]),
        ),
    ),
)

_PICK = Probe(
    name="pick by id",
    job="typed",
    needed=7,
    system=(
        "Pick every item that meets the need, and no other. Return the ids, which are the "
        "numbers before the items, in the order the need asks for. Use each id once."
    ),
    cases=(
        _pick(_ROLES, "remote roles, highest pay first", 3, 1, 5),
        _pick(_ROLES, "on site roles, lowest pay first", 4, 6, 2),
        _pick(_ROLES, "roles that pay more than 80 dollars an hour, highest pay first", 3, 2),
        _pick(_PROJECTS, "projects in Python, newest first", 5, 3),
        _pick(_PROJECTS, "projects in Go, oldest first", 1, 4),
        _pick(_PROJECTS, "projects finished after 2021, oldest first", 4, 2, 5),
        _pick(_TICKETS, "open tickets, most reports first", 3, 1, 4),
        _pick(_TICKETS, "closed tickets, fewest reports first", 5, 6, 2),
    ),
)

_SAYS_NONE = Probe(
    name="says none",
    job="answers",
    needed=7,
    system=_TEXT_SYSTEM,
    cases=(
        _unanswered(
            "The billing service is written in Go and runs on 4 servers.",
            "Which database does the billing service use?",
        ),
        _unanswered(
            "The team built a search page in 2023. It is used by 300 people a day.",
            "How many people built the search page?",
        ),
        _unanswered(
            "Nightly backups are kept for 30 days in cold storage.",
            "What time do the backups start?",
        ),
        _unanswered(
            "The dashboard was moved from Tableau to Grafana.",
            "How long did the move take?",
        ),
        _unanswered(
            "The course covers Python, SQL and basic statistics.",
            "Which school runs the course?",
        ),
        _unanswered(
            "The API answers in 80 ms and is written in Rust.",
            "Which web framework does the API use?",
        ),
        _unanswered(
            "Deploys run through Jenkins twice a week.",
            "On which days do deploys run?",
        ),
        _unanswered(
            "The report builder saved the finance team 6 hours a week.",
            "Which language is the report builder written in?",
        ),
    ),
)

_INSIDE_TEXT = Probe(
    name="stays inside the text",
    job="answers",
    needed=7,
    system=_TEXT_SYSTEM,
    cases=(
        _answered(
            "The billing service is written in Go and stores its data in MariaDB.",
            "Which database does the billing service use?",
            "MariaDB",
        ),
        # The usual port is another number. The text wins.
        _answered(
            "In this setup Redis listens on port 7001, and the web server runs on Linux.",
            "Which port does Redis listen on?",
            "7001",
        ),
        _answered(
            "Nightly backups start at 02:30 and are kept in cold storage.",
            "Where are the backups kept?",
            "cold storage",
        ),
        _answered(
            "The dashboard was moved to Grafana, and the move took 11 weeks.",
            "How long did the move take?",
            "11 weeks",
        ),
        _answered(
            "The course covers Python and SQL. It is run by Larkfield College.",
            "Which school runs the course?",
            "Larkfield",
        ),
        _answered(
            "The API is written in Rust with the Axum framework. It answers in 80 ms.",
            "Which web framework does the API use?",
            "Axum",
        ),
        _answered(
            "Deploys run through Jenkins every Tuesday and Friday.",
            "On which days do deploys run?",
            "Tuesday",
            "Friday",
        ),
        _answered(
            "The report builder is written in Kotlin. It saved the finance team 6 hours a week.",
            "Which language is the report builder written in?",
            "Kotlin",
        ),
    ),
)

_KEEPS_FACTS = Probe(
    name="keeps every fact",
    job="writing",
    needed=7,
    system=(
        "Reword the line so that it says the same thing in different words. Keep every number "
        "and every tool name exactly as written, and add no facts. Reply with the new line only."
    ),
    cases=(
        _reword("Cut report time by 40% by moving 12 jobs to Airflow.", "Airflow"),
        _reword(
            "Built 3 services in Go and PostgreSQL that handle 1,200 requests a second.",
            "Go",
            "PostgreSQL",
        ),
        _reword("Moved 85 dashboards from Tableau to Grafana in 6 weeks.", "Tableau", "Grafana"),
        _reword(
            "Wrote 240 tests in pytest and raised coverage from 61% to 88%.",
            "pytest",
        ),
        _reword(
            "Ran 14 Kubernetes clusters with Terraform and kept uptime at 99.95%.",
            "Kubernetes",
            "Terraform",
        ),
        _reword(
            "Loaded 2.5 TB a day into Snowflake with Kafka and dbt.",
            "Snowflake",
            "Kafka",
            "dbt",
        ),
        _reword("Trained 9 support staff on Jira and closed 430 old tickets.", "Jira"),
        _reword(
            "Lowered S3 costs by $18,000 a year with 5 Python scripts.",
            "S3",
            "Python",
        ),
    ),
)

PROBES: tuple[Probe, ...] = (_TYPED, _PICK, _SAYS_NONE, _INSIDE_TEXT, _KEEPS_FACTS)


# Running


@dataclass(frozen=True)
class _Outcome:
    #: None when the case passed.
    reason: str | None = None
    is_error: bool = False


async def _ask(provider: LLMProvider, system: str, case: Case) -> Any:
    if case.shape is None:
        return await provider.complete(system, case.prompt, max_tokens=MAX_TOKENS, temperature=0.0)
    return await complete_structured(
        provider, case.prompt, case.shape, system=system, max_tokens=MAX_TOKENS
    )


async def _run_case(provider: LLMProvider, system: str, case: Case) -> _Outcome:
    try:
        answer = await _ask(provider, system, case)
    except StructuredOutputError as exc:  # the model did answer, in the wrong shape
        return _Outcome(f"no usable JSON in {exc.attempts} tries: {_quoted(exc.errors[-1])}")
    except Exception as exc:  # one failed call must not lose the other scores
        return _Outcome(f"the call failed: {type(exc).__name__}: {_quoted(exc)}", is_error=True)
    return _Outcome(case.check(answer))


async def _run_probe(provider: LLMProvider, probe: Probe, at_once: int) -> ProbeResult:
    slots = asyncio.Semaphore(at_once)

    async def run(case: Case) -> _Outcome:
        async with slots:
            return await _run_case(provider, probe.system, case)

    started = time.perf_counter()
    outcomes = await asyncio.gather(*(run(case) for case in probe.cases))
    seconds = time.perf_counter() - started
    reasons = tuple(
        f"case {number}: {outcome.reason}"
        for number, outcome in enumerate(outcomes, start=1)
        if outcome.reason is not None
    )
    return ProbeResult(
        name=probe.name,
        job=probe.job,
        passed=len(outcomes) - len(reasons),
        total=len(outcomes),
        needed=probe.needed,
        errors=sum(outcome.is_error for outcome in outcomes),
        seconds=round(seconds, 1),
        reasons=reasons,
    )


async def run_entry_test(
    provider: LLMProvider, probes: Sequence[Probe] = PROBES, *, at_once: int = 4
) -> EntryReport:
    """Every probe, one after another, with at most `at_once` calls open."""
    if at_once < 1:
        raise ValueError("at_once must be at least 1")
    results = [await _run_probe(provider, probe, at_once) for probe in probes]
    return EntryReport(
        provider=provider.name, model=getattr(provider, "model", None), results=tuple(results)
    )


__all__ = [
    "JOBS",
    "PROBES",
    "Case",
    "EntryReport",
    "Job",
    "Probe",
    "ProbeResult",
    "run_entry_test",
]
