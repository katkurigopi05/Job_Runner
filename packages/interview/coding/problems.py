"""Read the server-side coding problem bank."""

from pathlib import Path

from pydantic import TypeAdapter

from packages.interview.coding.contracts import Problem

PROBLEM_PATH = Path(__file__).resolve().parents[3] / "seeds" / "coding_problems.json"
_BANK = TypeAdapter(list[Problem])


def load_problems() -> dict[str, Problem]:
    try:
        content = PROBLEM_PATH.read_bytes()
    except FileNotFoundError:
        return {}
    problems = _BANK.validate_json(content)
    by_id = {problem.id: problem for problem in problems}
    if len(by_id) != len(problems):
        raise ValueError("Coding problem IDs must be unique.")
    return by_id
