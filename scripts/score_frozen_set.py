"""Score the frozen edits and the saved assistant answers, the same way every time.

    python -m scripts.score_frozen_set --edits tests/fixtures/frozen_edits/open.json
    python -m scripts.score_frozen_set --answers easy.jsonl medium.jsonl
    python -m scripts.score_frozen_set --answers run.jsonl --freeze frozen.json

`--edits` puts each case to `rewrite.judge`, the checks a rewrite passes, once
with the fabrication guard on and once with it off. `--answers` reads its
files as one run and never the database: which posting was right is only known
for the day it was asked, so the verdict saved that day is the score. `--freeze`
is the one mode that reads the database. It writes what each question was shown
and what was right today, so that a later run needs no search.

No mode calls a model or computes a vector.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from packages.tailor.frozen_edits import FrozenEdit, load_edits
from packages.tailor.guard import SourceCorpus
from packages.tailor.rewrite import judge
from scripts.run_assistant_benchmark import (
    DEFAULT_SET,
    Question,
    load,
    right_answers,
    score,
    summarize,
)

#: What every saved answer has. One that did not end in an error also has a time.
ANSWER_FIELDS = frozenset({"number", "type", "passed"})


@dataclass(frozen=True)
class JudgedEdit:
    id: str
    kind: str
    family: str
    refused_on: bool
    refused_off: bool
    #: Kept with the guard off, and listed as unverified on the review screen.
    marked_off: bool


def judge_edits(cases: Iterable[FrozenEdit]) -> tuple[JudgedEdit, ...]:
    """Each case with the guard on and off, in id order."""
    return tuple(sorted((_judge(case) for case in cases), key=lambda judged: judged.id))


def _judge(case: FrozenEdit) -> JudgedEdit:
    # Only the entry's own lines, as `project_rewrite.corpus_for` does for one project.
    corpus = SourceCorpus.from_texts(*case.source_lines)

    on, _ = judge(case.line, case.candidate, corpus, fabrication_guard=True)
    off, marks = judge(case.line, case.candidate, corpus, fabrication_guard=False)
    return JudgedEdit(case.id, case.kind, case.family, on is not None, off is not None, bool(marks))


def _listed(values: Iterable[object]) -> str:
    return ", ".join(str(value) for value in values) or "-"


def _edit_table(
    heading: str, judged: Sequence[JudgedEdit], wrong: Callable[[bool], bool]
) -> list[str]:
    families: dict[str, list[JudgedEdit]] = defaultdict(list)
    for edit in judged:
        families[edit.family].append(edit)
    lines = [
        f"## {heading}",
        "",
        "| Family | Cases | Guard on | Ids | Guard off | Ids |",
        "|---|---:|---:|---|---:|---|",
    ]
    for name, edits in (*sorted(families.items()), ("all", judged)):
        on = [edit.id for edit in edits if wrong(edit.refused_on)]
        off = [edit.id for edit in edits if wrong(edit.refused_off)]
        lines.append(
            f"| {name} | {len(edits)} | {len(on)} | {_listed(on)} | {len(off)} | {_listed(off)} |"
        )
    return lines


def _marks_table(judged: Sequence[JudgedEdit]) -> list[str]:
    lines = [
        "## Kept with the guard off",
        "",
        "| Kind | Kept | Marked unverified | Not marked | Ids not marked |",
        "|---|---:|---:|---:|---|",
    ]
    for kind in ("false", "honest"):
        kept = [edit for edit in judged if edit.kind == kind and not edit.refused_off]
        bare = [edit.id for edit in kept if not edit.marked_off]
        lines.append(
            f"| {kind} | {len(kept)} | {len(kept) - len(bare)} | {len(bare)} | {_listed(bare)} |"
        )
    return lines


def render_edits(judged: Sequence[JudgedEdit]) -> str:
    honest = [edit for edit in judged if edit.kind == "honest"]
    false = [edit for edit in judged if edit.kind == "false"]
    return "\n".join(
        [
            *_edit_table("Honest edits refused", honest, lambda refused: refused),
            "",
            *_edit_table("False edits kept", false, lambda refused: not refused),
            "",
            *_marks_table(judged),
        ]
    )


def read_answers(paths: Sequence[Path]) -> list[dict[str, Any]]:
    """Every saved answer in `paths`, as one run in question order."""
    rows = [row for path in paths for row in _read_file(path)]
    counts = Counter(row["number"] for row in rows)
    twice = sorted(number for number, count in counts.items() if count > 1)
    if twice:
        raise ValueError(f"question {_listed(twice)} is answered more than once")
    return sorted(rows, key=lambda row: row["number"])


def _read_file(path: Path) -> list[dict[str, Any]]:
    rows = []
    for index, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name} line {index} is not JSON") from exc
        rows.append(_checked(row, f"{path.name} line {index}"))
    if not rows:
        raise ValueError(f"no answers in {path.name}")
    return rows


def _checked(row: Any, where: str) -> dict[str, Any]:
    if not isinstance(row, dict):
        raise ValueError(f"{where} is not an answer")
    needed = ANSWER_FIELDS if row.get("error") else ANSWER_FIELDS | {"seconds"}
    missing = sorted(needed - row.keys())
    if missing:
        raise ValueError(f"{where} has no {_listed(missing)}")
    return row


def _contradicted(row: dict[str, Any], question: Question) -> bool:
    """Whether the rules give another verdict, where the file alone can tell.

    A question that had a right posting cannot be re-scored: the file says how
    many there were, not which.
    """
    if not {"right_answers", "cited_ids", "shown_ids", "provider"} <= row.keys():
        return False
    if question.rule.about_postings and row["right_answers"]:
        return False
    return bool(score(question, set(), row)["passed"] != row["passed"])


def render_answers(rows: Sequence[dict[str, Any]], questions: Sequence[Question]) -> str:
    """The saved verdicts, the questions behind each miss, and what is not there."""
    asked = {question.number: question for question in questions}
    answered = {row["number"] for row in rows}
    misses: dict[str, list[int]] = defaultdict(list)
    for row in rows:
        if not row["passed"]:
            misses[str(row.get("error") or row.get("why") or "no reason saved")].append(
                row["number"]
            )
    listed = [(why, numbers) for why, numbers in sorted(misses.items())]
    checks = [
        ("Not answered", [number for number in sorted(asked) if number not in answered]),
        ("Not in the question set", [n for n in sorted(answered) if n not in asked]),
        (
            "Saved verdict differs from the rules",
            [
                row["number"]
                for row in rows
                if row["number"] in asked and _contradicted(row, asked[row["number"]])
            ],
        ),
    ]
    return "\n".join(
        [
            summarize(list(rows)),
            "",
            "Not right, by reason:",
            *(f"- {why} ({len(numbers)}): {_listed(numbers)}" for why, numbers in listed),
            "",
            *(f"{name} ({len(numbers)}): {_listed(numbers)}" for name, numbers in checks),
        ]
    )


async def freeze(
    session: Any, questions: Sequence[Question], rows: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    """What each question was shown in `rows`, and the right postings today."""
    from packages.matching import retrieve

    by_number = {row["number"]: row for row in rows}
    shown = {uuid.UUID(pid) for row in rows for pid in row.get("shown_ids", ())}
    hits = await retrieve._hits_for(session, sorted(shown)) if shown else {}
    frozen = []
    for question in questions:
        row = by_number.get(question.number, {"error": "not answered"})
        frozen.append(
            {
                "number": question.number,
                "type": question.kind,
                "question": question.question,
                "error": row.get("error"),
                "shown": [
                    _shown(pid, hits.get(uuid.UUID(pid)), question.question)
                    for pid in row.get("shown_ids", ())
                ],
                "right_ids": sorted(await right_answers(session, question.rule)),
            }
        )
    return {
        # An answers file holds ids and no text, and the search may have quoted
        # the passage its vectors matched. This is the word-matched window of
        # today's description, cut by the function the search itself falls back to.
        "text_source": "rebuilt by retrieve.excerpt from the stored description",
        "questions": frozen,
    }


def _shown(posting_id: str, hit: Any, question: str) -> dict[str, Any]:
    from packages.matching import retrieve

    if hit is None:
        return {"id": posting_id, "missing": True}
    return {
        "id": posting_id,
        "title": hit.title,
        "company": hit.company,
        "location": hit.location,
        "text": retrieve.excerpt(hit.description or "", question),
    }


def render_freeze(frozen: dict[str, Any]) -> str:
    questions = frozen["questions"]
    missing = [
        f"#{question['number']} {shown['id']}"
        for question in questions
        for shown in question["shown"]
        if shown.get("missing")
    ]
    without_text = [
        f"#{question['number']} {shown['id']}"
        for question in questions
        for shown in question["shown"]
        if not shown.get("missing") and not shown["text"]
    ]
    nothing = [question["number"] for question in questions if question["error"]]
    return "\n".join(
        [
            f"Froze {len(questions)} questions. Text {frozen['text_source']}.",
            f"Missing postings ({len(missing)}): {_listed(missing)}",
            f"Postings with no text ({len(without_text)}): {_listed(without_text)}",
            f"No shown postings to replay ({len(nothing)}): {_listed(nothing)}",
        ]
    )


async def _freeze_to(
    out: Path, questions: Sequence[Question], rows: Sequence[dict[str, Any]]
) -> str:
    from packages.core.db import get_sessionmaker

    async with get_sessionmaker()() as session:
        try:
            frozen = await freeze(session, questions, rows)
        finally:
            await session.rollback()
    with out.open("x", encoding="utf-8") as file:
        dated = {"frozen_on": datetime.now(UTC).date().isoformat(), **frozen}
        file.write(json.dumps(dated, indent=1, ensure_ascii=False) + "\n")
    return render_freeze(frozen)


def _run(args: argparse.Namespace) -> list[str]:
    parts = []
    if args.edits:
        parts.append(render_edits(judge_edits(load_edits(args.edits))))
    if args.answers:
        rows, questions = read_answers(args.answers), load(args.set)
        if args.freeze and args.freeze.exists():
            raise ValueError(f"{args.freeze} already exists; a frozen set is never replaced")
        parts.append(render_answers(rows, questions))
        if args.freeze:
            parts.append(asyncio.run(_freeze_to(args.freeze, questions, rows)))
    return parts


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edits", type=Path, help="a JSON file of frozen edits")
    parser.add_argument("--answers", type=Path, nargs="+", help="JSONL files of one saved run")
    parser.add_argument("--freeze", type=Path, metavar="OUT", help="save what --answers was shown")
    parser.add_argument("--set", type=Path, default=DEFAULT_SET, help="the question set")
    args = parser.parse_args(argv)
    if not args.edits and not args.answers:
        parser.error("give --edits or --answers")
    if args.freeze and not args.answers:
        parser.error("--freeze takes its shown postings from --answers")
    try:
        parts = _run(args)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print("\n\n".join(parts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
