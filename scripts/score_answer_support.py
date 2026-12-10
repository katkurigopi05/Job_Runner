"""Score frozen private answer reviews; never calls a model or database.

python -m scripts.score_answer_support storage/evaluation/answers.json [--provisional]
Input is a JSON array of AnswerReview records. Add --repeats 3 for a single
harness stage with three reviews per question. Output contains aggregates only.
"""

import argparse
import json
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from apps.api.answer_support import AnswerReview, score
from packages.core.config import get_settings


def attempt_support(records: list[AnswerReview], repeats: int) -> dict[str, int | float | None]:
    """Summarize one fully captured cohort using its case:stage:repeat IDs."""
    if repeats < 1 or not records:
        raise ValueError("a repeated cohort needs reviews and a positive repeat count")
    stages = set()
    cases: dict[str, dict[int, bool]] = {}
    pending = 0
    for record in records:
        case, stage, attempt = record.case_id.rsplit(":", 2)
        index = int(attempt)
        attempts = cases.setdefault(case, {})
        if not case or not stage or not 1 <= index <= repeats or index in attempts:
            raise ValueError("invalid or duplicate attempt")
        stages.add(stage)
        verdicts = {line.verdict for line in record.lines}
        pending += "pending" in verdicts
        attempts[index] = "supported" in verdicts and verdicts <= {"supported", "non_factual"}

    if len(stages) != 1 or any(len(attempts) != repeats for attempts in cases.values()):
        raise ValueError("expected one stage with every repeat present for every case")
    count = len(cases)
    return {
        "questions": count,
        "repeats": repeats,
        "pending_attempts": pending,
        "first_attempt_support_rate": None
        if pending
        else sum(case[1] for case in cases.values()) / count,
        "any_attempt_support_rate": None
        if pending
        else sum(any(case.values()) for case in cases.values()) / count,
        "every_attempt_support_rate": None
        if pending
        else sum(all(case.values()) for case in cases.values()) / count,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--provisional", action="store_true")
    parser.add_argument("--repeats", type=int, help="expected repeats per question for one stage")
    args = parser.parse_args()
    try:
        path = args.input.resolve()
        if not path.is_relative_to(Path(get_settings().storage_root).resolve()):
            parser.error("private answer reviews must stay under storage_root")
        records = TypeAdapter(list[AnswerReview]).validate_json(path.read_bytes())
        report = score(records, provisional=args.provisional).model_dump()
        if args.repeats is not None:
            report["attempt_support"] = attempt_support(records, args.repeats)
    except (OSError, ValidationError, ValueError):
        # Pydantic's normal message includes input values, possibly private text.
        parser.error("invalid or unfinished review; check coverage privately or use --provisional")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
