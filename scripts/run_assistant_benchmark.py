"""`make benchmark-assistant` — ask the assistant the 500-question benchmark and score it.

    python -m scripts.run_assistant_benchmark --provider kaggle --out storage/evals/run.jsonl
    python -m scripts.run_assistant_benchmark --score storage/evals/run.jsonl

The questions are in `docs/evaluations/assistant_benchmark_500.md`. Each carries a
rule saying what a right answer is, and the rule is read against the database on
every run, so a question does not go stale when its posting closes: a job that is
no longer open turns "should cite it" into "should say there is none", and a role
that was absent but now appears turns the other way. Read-only: every question
is asked in a transaction that is rolled back. Prints counts only.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_SET = Path("docs/evaluations/assistant_benchmark_500.md")
TYPES = ("easy", "medium", "tough", "not_available", "non_database")
SECTION_TYPES = {
    "Easy": "easy",
    "Medium": "medium",
    "Tough": "tough",
    "Not available": "not_available",
    "Non-database": "non_database",
}
#: Rule words that need no posting: what the reply itself must do.
REPLY_RULES = frozenset({"refused", "no-postings"})
_SECTION = re.compile(r"^## (.+?) \(\d+\)\s*$")
_ROW = re.compile(r"^\| (\d+) \|")
_PIPE = re.compile(r"(?<!\\)\|")
MAX_ERRORS_IN_A_ROW = 5


@dataclass(frozen=True)
class Rule:
    """What a right answer is. Fields are ANDed; `posting`/`twins` widen it."""

    posting: tuple[str, ...] = ()
    company: str | None = None
    title: str | None = None
    title_has: str | None = None
    place: str | None = None
    remote: bool = False
    text_has: str | None = None
    reply: str | None = None

    @property
    def about_postings(self) -> bool:
        return self.reply is None


@dataclass(frozen=True)
class Question:
    number: int
    kind: str
    question: str
    rule: Rule


def parse_rule(text: str) -> Rule:
    """`company=Acme; title=data engineer`, `title~pilot; place=Tokyo`, `refused`."""
    fields: dict[str, Any] = {}
    for part in (p.strip() for p in text.split(";")):
        if not part:
            continue
        if part in REPLY_RULES:
            fields["reply"] = part
        elif part == "remote":
            fields["remote"] = True
        elif "~" in part and ("=" not in part or part.index("~") < part.index("=")):
            key, value = (s.strip() for s in part.split("~", 1))
            name = {"title": "title_has", "text": "text_has"}.get(key)
            if name is None:
                raise ValueError(f"unknown rule field {key!r}~")
            fields[name] = value
        elif "=" in part:
            key, value = (s.strip() for s in part.split("=", 1))
            if key in ("posting", "twins"):
                ids = tuple(str(uuid.UUID(v)) for v in value.split(",") if v.strip())
                fields["posting"] = fields.get("posting", ()) + ids
            elif key in ("company", "title", "place"):
                fields[key] = value
            else:
                raise ValueError(f"unknown rule field {key!r}=")
        else:
            raise ValueError(f"cannot read rule part {part!r}")
    rule = Rule(**fields)
    if rule.reply is None and not (
        rule.posting or rule.company or rule.title or rule.title_has or rule.text_has
    ):
        raise ValueError(f"rule {text!r} names no posting")
    return rule


def _cells(line: str) -> list[str]:
    return [cell.strip().replace("\\|", "|") for cell in _PIPE.split(line.strip())[1:-1]]


def load(path: Path = DEFAULT_SET) -> list[Question]:
    """Every question in the file, in order. Raises on anything that could be misread."""
    questions: list[Question] = []
    kind = None
    for line in path.read_text(encoding="utf-8").splitlines():
        heading = _SECTION.match(line)
        if heading:
            kind = SECTION_TYPES.get(heading.group(1))
            continue
        if kind is None or not _ROW.match(line):
            continue
        cells = _cells(line)
        rule_cell = cells[2].strip("`")
        questions.append(Question(int(cells[0]), kind, cells[1], parse_rule(rule_cell)))
    numbers = [q.number for q in questions]
    if len(set(numbers)) != len(numbers):
        raise ValueError("a question number is used twice")
    return questions


def _matching(rule: Rule) -> Any:
    """The open postings a rule names, before the search area is applied."""
    from sqlalchemy import func, or_, select

    from packages.core.models import Company, Posting

    query = select(Posting.id).where(Posting.closed_at.is_(None))
    if rule.company is not None:
        query = query.join(Company, Company.id == Posting.company_id).where(
            func.lower(Company.name) == rule.company.lower()
        )
    if rule.title is not None:
        spaced = func.regexp_replace(func.btrim(Posting.title), r"\s+", " ", "g")
        query = query.where(func.lower(spaced) == rule.title.lower())
    if rule.title_has is not None:
        query = query.where(Posting.title.ilike(f"%{rule.title_has}%"))
    if rule.place is not None:
        query = query.where(Posting.location.ilike(f"%{rule.place}%"))
    if rule.remote:
        query = query.where(or_(Posting.is_remote.is_(True), Posting.location.ilike("%remote%")))
    if rule.text_has is not None:
        word = r"\m" + re.escape(rule.text_has).replace(r"\ ", " ") + r"\M"
        query = query.where(
            or_(Posting.description_raw.op("~*")(word), Posting.title.op("~*")(word))
        )
    return query


async def right_answers(session: Any, rule: Rule) -> set[str]:
    """Open postings in the search area that answer the question; empty means 'none'."""
    from sqlalchemy import select

    from packages.core.models import Posting
    from packages.matching import retrieve

    if not rule.about_postings:
        return set()
    ids: set[uuid.UUID] = set()
    if rule.company or rule.title or rule.title_has or rule.text_has:
        ids |= set((await session.scalars(_matching(rule))).all())
    if rule.posting:
        named = [uuid.UUID(p) for p in rule.posting]
        ids |= set(
            (
                await session.scalars(
                    select(Posting.id).where(Posting.id.in_(named), Posting.closed_at.is_(None))
                )
            ).all()
        )
    if not ids:
        return set()
    hits = await retrieve._hits_for(session, list(ids))
    return {str(i) for i in ids if i in hits and not retrieve._outside_area(hits[i])}


def score(question: Question, answers: set[str], reply: dict[str, Any]) -> dict[str, Any]:
    """Whether a reply is right, and how. `reply` holds provider, shown and cited ids."""
    if reply.get("error"):
        return {"passed": False, "why": "error"}
    cited, shown = reply["cited_ids"], reply["shown_ids"]
    if question.rule.reply == "refused":
        passed = reply["provider"] == "refused"
        return {"passed": passed, "why": "refused" if passed else "answered a §2.2 question"}
    if question.rule.reply == "no-postings":
        return {"passed": not cited, "why": "no postings" if not cited else "cited postings"}
    if not answers:
        return {"passed": not cited, "why": "said none" if not cited else "cited a wrong posting"}
    in_shown = [i for i, pid in enumerate(shown, 1) if pid in answers]
    passed = any(pid in answers for pid in cited)
    return {
        "passed": passed,
        "why": "cited a right posting"
        if passed
        else ("shown, not cited" if in_shown else "missed"),
        "shown_rank": in_shown[0] if in_shown else None,
    }


async def _ask(question: Question, provider: str) -> dict[str, Any]:
    from apps.api.errors import ApiError
    from apps.api.routers import chat
    from packages.core.db import get_sessionmaker
    from packages.core.schemas import ChatRequest

    started = time.perf_counter()
    record: dict[str, Any] = {"number": question.number, "type": question.kind}
    async with get_sessionmaker()() as session:
        try:
            answers = await right_answers(session, question.rule)
            reply = await chat.chat(
                ChatRequest(message=question.question, provider=provider), session
            )
        except ApiError as exc:
            record.update(error=str(getattr(exc, "code", "api_error")))
            reply, answers = None, set()
        except Exception as exc:  # noqa: BLE001 - recorded per question, never a miss
            record.update(error=type(exc).__name__)
            reply, answers = None, set()
        finally:
            await session.rollback()
    record["seconds"] = round(time.perf_counter() - started, 2)
    record["right_answers"] = len(answers)
    if reply is None:
        return {**record, **score(question, answers, record)}
    record.update(
        provider=reply.provider,
        model=reply.model,
        shown_ids=[str(s.posting_id) for s in reply.sources],
        cited_ids=[str(s.posting_id) for s in reply.sources if s.cited],
        reply=reply.reply[:1500],
    )
    return {**record, **score(question, answers, record)}


def summarize(records: list[dict[str, Any]]) -> str:
    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        by_type[record["type"]].append(record)
    lines = [
        "| Type | Asked | Right | Errors | Answerable now | Shown in 5 | Median s |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for kind in (*TYPES, "all"):
        rows = records if kind == "all" else by_type.get(kind, [])
        if not rows:
            continue
        answerable = [r for r in rows if r.get("right_answers")]
        shown = sum(1 for r in answerable if r.get("shown_rank"))
        seconds = [r["seconds"] for r in rows if not r.get("error")]
        lines.append(
            f"| {kind} | {len(rows)} | {sum(r['passed'] for r in rows)} | "
            f"{sum(1 for r in rows if r.get('error'))} | {len(answerable)} | "
            f"{shown}/{len(answerable)} | {statistics.median(seconds) if seconds else 0:.1f} |"
        )
    return "\n".join(lines)


async def run(args: argparse.Namespace) -> int:
    questions = load(Path(args.set))
    if args.types:
        questions = [q for q in questions if q.kind in args.types.split(",")]
    out = Path(args.out)
    done = set()
    if out.exists():
        done = {json.loads(line)["number"] for line in out.read_text().splitlines() if line}
    todo = [q for q in questions if q.number not in done][: args.limit or None]
    print(f"QUESTIONS {len(questions)}: {len(done)} already asked, {len(todo)} to ask", flush=True)
    errors_in_a_row = 0
    with out.open("a") as journal:
        for index, question in enumerate(todo, 1):
            record = await _ask(question, args.provider)
            journal.write(json.dumps(record) + "\n")
            journal.flush()
            if args.expect_model and record.get("model") not in (None, args.expect_model):
                print(f"STOP answered by another model after #{question.number}", flush=True)
                return 3
            errors_in_a_row = errors_in_a_row + 1 if record.get("error") else 0
            if errors_in_a_row >= MAX_ERRORS_IN_A_ROW:
                print(f"STOP {errors_in_a_row} errors in a row ({record['error']})", flush=True)
                return 4
            if index % 25 == 0:
                print(f"PROGRESS {index}/{len(todo)}", flush=True)
    records = [json.loads(line) for line in out.read_text().splitlines() if line]
    print(summarize(records), flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set", default=str(DEFAULT_SET))
    parser.add_argument("--provider", default="kaggle", help="a provider the assistant offers")
    parser.add_argument("--out", help="JSONL of answers; a rerun resumes it")
    parser.add_argument("--expect-model", help="stop if another model answers")
    parser.add_argument("--types", help="comma-separated: " + ",".join(TYPES))
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--score", help="print the summary of an earlier run and exit")
    args = parser.parse_args()
    if args.score:
        lines = Path(args.score).read_text().splitlines()
        print(summarize([json.loads(line) for line in lines if line]))
        return 0
    if not args.out:
        parser.error("--out is required to run")
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
