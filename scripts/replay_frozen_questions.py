"""Ask Kaggle's Qwen4 the frozen questions once, then score its saved answers at will.

    python -m scripts.replay_frozen_questions --ask FILE --out RUN.jsonl --half even
    python -m scripts.replay_frozen_questions --score RUN.jsonl --questions FILE

The jobs each question was shown are in FILE, so nothing is searched. Scoring
runs the saved raw answers through the current code with no model and no
database: score one RUN.jsonl from two checkouts to compare them.

What the file does not hold is not in the prompt: the search's reach, totals and
area lines. The coverage line counts the frozen jobs only. For a question naming
a skill, `--ask` reads how each job asks for it from the configured database, as
the live prompt does.

Odd-numbered questions are held out: their totals are printed, never which they are.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError

from apps.api.chat_facts import render_postings
from apps.api.chat_selection import EvidenceItem
from apps.api.provider_errors import PROVIDER_FAILURES
from apps.api.routers import chat
from packages.core import db
from packages.llm.answer_harness import digest
from packages.llm.kaggle import QWEN4_MODEL
from packages.matching.retrieve import Passage, Retrieval
from scripts import run_assistant_benchmark as benchmark

MAX_AT_ONCE = 4
MAX_FAILURES_IN_A_ROW = 5
#: What `chat.selected_reply` sends; a test holds the two together.
SELECTION_OPTIONS: Mapping[str, Any] = {"max_tokens": 180, "temperature": 0.0}
BENCHMARK_SET = Path(__file__).resolve().parents[1] / benchmark.DEFAULT_SET
Half = Literal["even", "odd", "all"]


class ReplayError(RuntimeError):
    """The replay cannot go on. Its message is safe to print."""


class _Frozen(BaseModel):
    # Input is hidden from errors: it may be a held-out question.
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)


class FrozenJob(_Frozen):
    id: UUID
    missing: bool = False
    title: str = ""
    company: str | None = None
    location: str | None = None
    text: str = ""


class FrozenQuestion(_Frozen):
    number: int
    type: str
    question: str
    shown: tuple[FrozenJob, ...]
    right_ids: tuple[UUID, ...]

    @property
    def is_even(self) -> bool:
        return self.number % 2 == 0

    @property
    def has_missing_job(self) -> bool:
        return any(job.missing for job in self.shown)

    @property
    def digest(self) -> str:
        return digest(self.model_dump_json())


class Answer(_Frozen):
    number: int
    question_sha256: str
    prompt_sha256: str
    model: str
    raw: str
    seconds: float


def _unique_numbers(rows: Sequence[FrozenQuestion] | Sequence[Answer], what: str) -> None:
    if len({row.number for row in rows}) != len(rows):
        raise ReplayError(f"a question number is used twice in the {what}")


def load_questions(path: Path) -> list[FrozenQuestion]:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))["questions"]
        questions = [FrozenQuestion.model_validate(row) for row in rows]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ReplayError(f"cannot read the questions file ({type(exc).__name__})") from None
    _unique_numbers(questions, "questions file")
    return questions


def load_answers(path: Path) -> list[Answer]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        answers = [Answer.model_validate_json(line) for line in lines if line]
    except (OSError, ValidationError) as exc:
        raise ReplayError(f"cannot read the answers file ({type(exc).__name__})") from None
    _unique_numbers(answers, "answers file")
    return answers


def _check_same_questions(answers: Sequence[Answer], questions: Sequence[FrozenQuestion]) -> None:
    """P1, P2 … only mean something against the jobs the model was shown."""
    digests = {q.number: q.digest for q in questions}
    changed = sum(digests.get(a.number) != a.question_sha256 for a in answers)
    if changed:
        raise ReplayError(f"{changed} saved answers are not to the questions in this file")


def ready_for(question: FrozenQuestion) -> chat.Ready:
    """The question as the live route would hold it, with no prompt built yet."""
    passages = tuple(
        Passage(
            label=f"P{place}",
            posting_id=job.id,
            title=job.title,
            company=job.company,
            location=job.location,
            url="",
            excerpt=job.text,
            application_status=None,
        )
        for place, job in enumerate(question.shown, 1)
    )
    found = Retrieval(attempted=True, searched=len(passages), passages=passages)
    return chat.Ready(
        selected="kaggle",
        include_mail=False,
        prompt="",
        found=found,
        selection_evidence=tuple(
            EvidenceItem(id=p.label, text=p.excerpt or p.title, source_label=p.label)
            for p in passages
        ),
        selection_summary=render_postings(found, include_sources=False),
        question=question.question.strip(),
    )


async def ready_to_ask(question: FrozenQuestion) -> tuple[chat.Ready, int]:
    """The question with its prompt, and how many jobs' requirements were not readable."""
    ready = ready_for(question)
    skills = chat.skills_asked_about(ready.question)
    requirements: dict[UUID, dict[str, Any] | None] = {}
    if skills:
        async with db.get_sessionmaker()() as session:
            requirements = await chat._requirements_of(session, ready.found)
            await session.rollback()
    unread = sum(requirements.get(job.id) is None for job in question.shown) if skills else 0
    prompt = chat.selection_prompt(
        ready.question,
        ready.found,
        ready.selection_evidence or (),
        skills=chat.skill_lines(ready.found, skills, requirements),
    )
    return replace(ready, prompt=prompt), unread


def prompt_digest(system: str, prompt: str) -> str:
    return digest(f"{system}\0{prompt}")


async def kaggle_qwen4() -> Any:
    """The Kaggle provider with Qwen4 loaded, or a refusal. Nothing stands in for it."""
    try:
        provider, _ = chat.provider_for("kaggle")
        if provider.name != "kaggle":
            raise ReplayError("only Kaggle may be asked")
        status = await provider.health()
    except PROVIDER_FAILURES as exc:
        raise ReplayError(f"Kaggle is not available ({type(exc).__name__})") from None
    if status.state != "ready":
        raise ReplayError(f"Kaggle is not ready ({status.state})")
    if status.model != QWEN4_MODEL:
        raise ReplayError("Kaggle has another model loaded, not Qwen4")
    return provider


async def _answer(question: FrozenQuestion, prompt: str, provider: Any) -> Answer:
    started = time.monotonic()
    raw = await provider.complete(chat.SELECTION_SYSTEM, prompt, **SELECTION_OPTIONS)
    seconds = round(time.monotonic() - started, 2)
    if provider.model != QWEN4_MODEL:
        raise ReplayError("another model answered")
    return Answer(
        number=question.number,
        question_sha256=question.digest,
        prompt_sha256=prompt_digest(chat.SELECTION_SYSTEM, prompt),
        model=provider.model,
        raw=raw,
        seconds=seconds,
    )


async def _ask_all(
    todo: Sequence[tuple[FrozenQuestion, str]], provider: Any, out: Path
) -> tuple[int, Counter[str]]:
    """Ask with at most `MAX_AT_ONCE` calls open; stop when failures run on."""
    waiting = iter(todo)
    failures: Counter[str] = Counter()
    saved = in_a_row = 0

    with out.open("a", encoding="utf-8") as journal:

        async def worker() -> None:
            nonlocal saved, in_a_row
            while in_a_row < MAX_FAILURES_IN_A_ROW and (item := next(waiting, None)):
                try:
                    answer = await _answer(*item, provider)
                except PROVIDER_FAILURES as exc:
                    # The class only: a message may name the connection.
                    failures[type(exc).__name__] += 1
                    in_a_row += 1
                    continue
                journal.write(answer.model_dump_json() + "\n")
                journal.flush()
                saved += 1
                in_a_row = 0

        async with asyncio.TaskGroup() as group:
            for _ in range(MAX_AT_ONCE):
                group.create_task(worker())
    return saved, failures


async def ask(path: Path, out: Path, *, half: Half = "all", limit: int | None = None) -> int:
    """Ask what is left of the file; 0 when every question chosen has an answer saved."""
    questions = load_questions(path)
    answers = load_answers(out) if out.exists() else []
    _check_same_questions(answers, questions)
    chosen = [q for q in questions if half == "all" or q.is_even == (half == "even")]
    missing = sum(q.has_missing_job for q in chosen)
    unshown = sum(not q.shown for q in chosen)
    askable = [q for q in chosen if q.shown and not q.has_missing_job]
    done = {a.number for a in answers}
    left = [q for q in askable if q.number not in done]
    todo = left[:limit]
    print(
        f"QUESTIONS {len(chosen)} ({half}): skipped {missing} with a missing job, "
        f"{unshown} shown no jobs; {len(askable) - len(left)} already asked, {len(todo)} to ask",
        flush=True,
    )
    if not todo:
        return 0
    provider = await kaggle_qwen4()
    # Every prompt is built before the first call, so a database fault costs none.
    prepared = [await ready_to_ask(q) for q in todo]
    if unread := sum(count for _, count in prepared):
        print(f"NOTE {unread} jobs have no readable requirements for the skill asked about")
    pairs = [(q, ready.prompt) for q, (ready, _) in zip(todo, prepared, strict=True)]
    saved, failures = await _ask_all(pairs, provider, out)
    print(f"SAVED {saved} of {len(todo)}; failed: {dict(failures) or 'none'}", flush=True)
    return 0 if saved == len(todo) else 4


def _score_one(answer: Answer, frozen: FrozenQuestion, rule: benchmark.Question) -> dict[str, Any]:
    reply = chat.selection_reply_for(ready_for(frozen), answer.model, answer.raw)
    return benchmark.score(
        rule,
        {str(right) for right in frozen.right_ids},
        {
            "provider": reply.provider,
            "shown_ids": [str(s.posting_id) for s in reply.sources],
            "cited_ids": [str(s.posting_id) for s in reply.sources if s.cited],
        },
    )


def score_file(
    run: Path, questions_file: Path, rules: Mapping[int, benchmark.Question] | None = None
) -> str:
    """The report on a saved run: passes by type, and the even misses by reason."""
    answers = load_answers(run)
    questions = load_questions(questions_file)
    _check_same_questions(answers, questions)
    if rules is None:
        rules = {q.number: q for q in benchmark.load(BENCHMARK_SET)}
    frozen = {q.number: q for q in questions}
    if any(
        a.number not in rules or rules[a.number].question != frozen[a.number].question
        for a in answers
    ):
        raise ReplayError("the benchmark's rules are for other questions than this file's")
    asked: Counter[tuple[str, bool]] = Counter()
    right: Counter[tuple[str, bool]] = Counter()
    misses: dict[str, list[int]] = defaultdict(list)
    for answer in sorted(answers, key=lambda a: a.number):
        question = frozen[answer.number]
        result = _score_one(answer, question, rules[answer.number])
        key = (question.type, question.is_even)
        asked[key] += 1
        right[key] += result["passed"]
        if question.is_even and not result["passed"]:
            misses[result["why"]].append(question.number)
    return _report(asked, right, misses)


def _report(
    asked: Counter[tuple[str, bool]],
    right: Counter[tuple[str, bool]],
    misses: Mapping[str, Sequence[int]],
) -> str:
    kinds = sorted({kind for kind, _ in asked})
    lines = [
        "| Type | Even asked | Even right | Odd asked | Odd right |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, members in [*((kind, [kind]) for kind in kinds), ("all", kinds)]:
        cells = [
            sum(counts[kind, is_even] for kind in members)
            for is_even in (True, False)
            for counts in (asked, right)
        ]
        lines.append(f"| {name} | " + " | ".join(map(str, cells)) + " |")
    lines.append("Even misses:" if misses else "Even misses: none")
    for why, numbers in sorted(misses.items()):
        lines.append(f"  {why} ({len(numbers)}): {', '.join(map(str, numbers))}")
    return "\n".join(lines)


def _positive(text: str) -> int:
    if (value := int(text)) < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--ask", type=Path, metavar="FILE", help="ask Qwen4 these questions")
    mode.add_argument("--score", type=Path, metavar="RUN.jsonl", help="score saved answers")
    parser.add_argument("--out", type=Path, help="where --ask saves answers; a rerun resumes it")
    parser.add_argument("--questions", type=Path, help="the questions file --score reads")
    parser.add_argument("--half", choices=("even", "odd", "all"), default="all")
    parser.add_argument("--limit", type=_positive)
    args = parser.parse_args()
    if args.ask and not args.out:
        parser.error("--ask needs --out")
    if args.score and not args.questions:
        parser.error("--score needs --questions")
    try:
        if args.ask:
            return asyncio.run(ask(args.ask, args.out, half=args.half, limit=args.limit))
        print(score_file(args.score, args.questions))
    except ReplayError as exc:
        print(f"STOP {exc}")
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
