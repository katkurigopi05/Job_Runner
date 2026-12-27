"""Validate the coding bank and design prompt seeds."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest

from packages.interview.coding.contracts import DesignPrompt, Problem

SEEDS_DIR = Path(__file__).parent.parent / "seeds"
PROBLEMS = [
    Problem.model_validate(problem)
    for problem in json.loads((SEEDS_DIR / "coding_problems.json").read_text())
]
PROMPTS_FILE = SEEDS_DIR / "design_prompts.json"

JS_CHECK = """
const fs = require("node:fs");
const vm = require("node:vm");
const { isDeepStrictEqual } = require("node:util");
const { reference, starter, entrypoint, cases } = JSON.parse(fs.readFileSync(0, "utf8"));

function check(code, incompleteStarter = false) {
  const context = vm.createContext({});
  try {
    vm.runInContext(code, context);
  } catch (error) {
    if (incompleteStarter && error.name === "SyntaxError" && code.trimEnd().endsWith("{")) {
      return cases.map(() => false);
    }
    throw error;
  }
  const entry = vm.runInContext(entrypoint, context);
  if (typeof entry !== "function") throw new Error("entrypoint is not callable");
  return cases.map(({ args, expected }) => {
    try {
      const value = entry(...structuredClone(args));
      return value !== undefined && isDeepStrictEqual(JSON.parse(JSON.stringify(value)), expected);
    } catch {
      return false;
    }
  });
}

const results = { reference: check(reference), starter: check(starter, true) };
process.stdout.write(JSON.stringify(results));
"""


def load_prompts() -> list[DesignPrompt]:
    return [DesignPrompt.model_validate(prompt) for prompt in json.loads(PROMPTS_FILE.read_text())]


def test_problem_ids_unique() -> None:
    ids = [problem.id for problem in PROBLEMS]
    assert len(ids) == len(set(ids)), f"Duplicate problem IDs found: {ids}"


def test_problem_counts() -> None:
    """The 150 problems of the NeetCode list, by its categories, and 4 of our own outside it."""
    assert len(PROBLEMS) == 154
    assert Counter(problem.difficulty for problem in PROBLEMS) == {
        "easy": 31,
        "medium": 102,
        "hard": 21,
    }
    assert Counter(problem.category for problem in PROBLEMS) == {
        "Arrays & Hashing": 9,
        "Two Pointers": 5,
        "Sliding Window": 6,
        "Stack": 7,
        "Binary Search": 7,
        "Linked List": 11,
        "Trees": 15,
        "Tries": 3,
        "Heap / Priority Queue": 7,
        "Backtracking": 9,
        "Graphs": 13,
        "Advanced Graphs": 6,
        "1-D Dynamic Programming": 12,
        "2-D Dynamic Programming": 11,
        "Greedy": 8,
        "Intervals": 6,
        "Math & Geometry": 8,
        "Bit Manipulation": 7,
        None: 4,
    }


def test_prompt_ids_unique() -> None:
    ids = [prompt.id for prompt in load_prompts()]
    assert len(ids) == len(set(ids)), f"Duplicate prompt IDs found: {ids}"


def test_prompt_count() -> None:
    assert len(load_prompts()) == 10


def python_checks(code: str, problem: Problem, *, starter: bool = False) -> list[bool]:
    cases = problem.visible_tests + problem.hidden_tests
    namespace: dict = {}
    try:
        exec(code, namespace)
    except IndentationError:
        # The original bank shipped a declaration as the starter.
        if starter and code.rstrip().endswith(":"):
            return [False] * len(cases)
        raise
    entry = namespace[problem.entrypoint]
    assert callable(entry)
    passed = []
    for case in cases:
        try:
            value = entry(*deepcopy(case.args))
        except Exception:
            if not starter:
                raise
            passed.append(False)
        else:
            passed.append(value == case.expected)
    return passed


@pytest.mark.parametrize("problem", PROBLEMS, ids=lambda problem: problem.id)
def test_problem_seed(problem: Problem) -> None:
    cases = problem.visible_tests + problem.hidden_tests
    assert set(problem.signatures) == set(problem.reference) == {"python", "javascript"}
    assert [
        case.name
        for case, passed in zip(
            cases, python_checks(problem.reference["python"], problem), strict=True
        )
        if not passed
    ] == []
    assert not all(python_checks(problem.signatures["python"], problem, starter=True))

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is unavailable for the JavaScript checks")
    payload = {
        "reference": problem.reference["javascript"],
        "starter": problem.signatures["javascript"],
        "entrypoint": problem.entrypoint,
        "cases": [case.model_dump() for case in cases],
    }
    proc = subprocess.run(
        [node, "-e", JS_CHECK],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
    results = json.loads(proc.stdout)
    assert [
        case.name for case, passed in zip(cases, results["reference"], strict=True) if not passed
    ] == []
    assert not all(results["starter"])
