"""Tests for coding problem and design prompt seeds.

Verifies that:
- Every problem parses with the contract models
- IDs are unique
- Counts match the contract (8 easy, 8 medium, 4 hard)
- Each Python reference solution passes all its tests
- JavaScript references pass when node is available
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

import pytest

from packages.interview.coding.contracts import CaseSpec, DesignPrompt, Problem

SEEDS_DIR = Path(__file__).parent.parent / "seeds"
PROBLEMS_FILE = SEEDS_DIR / "coding_problems.json"
PROMPTS_FILE = SEEDS_DIR / "design_prompts.json"


def load_problems() -> list[Problem]:
    """Load and validate all coding problems."""
    with PROBLEMS_FILE.open() as f:
        data = json.load(f)
    return [Problem.model_validate(p) for p in data]


def load_prompts() -> list[DesignPrompt]:
    """Load and validate all design prompts."""
    with PROMPTS_FILE.open() as f:
        data = json.load(f)
    return [DesignPrompt.model_validate(p) for p in data]


def test_problem_ids_unique() -> None:
    """Every problem ID must be unique."""
    problems = load_problems()
    ids = [p.id for p in problems]
    assert len(ids) == len(set(ids)), f"Duplicate problem IDs found: {ids}"


def test_problem_counts() -> None:
    """Problem counts must match the contract: 8 easy, 8 medium, 4 hard."""
    problems = load_problems()
    counts = Counter(p.difficulty for p in problems)
    assert counts["easy"] == 8, f"Expected 8 easy problems, got {counts['easy']}"
    assert counts["medium"] == 8, f"Expected 8 medium problems, got {counts['medium']}"
    assert counts["hard"] == 4, f"Expected 4 hard problems, got {counts['hard']}"


def test_prompt_ids_unique() -> None:
    """Every prompt ID must be unique."""
    prompts = load_prompts()
    ids = [p.id for p in prompts]
    assert len(ids) == len(set(ids)), f"Duplicate prompt IDs found: {ids}"


def test_prompt_count() -> None:
    """Must have exactly 10 design prompts."""
    prompts = load_prompts()
    assert len(prompts) == 10, f"Expected 10 prompts, got {len(prompts)}"


@pytest.mark.parametrize("problem_idx", range(20))
def test_python_reference_passes(problem_idx: int) -> None:
    """Python reference solution must pass all tests (visible and hidden)."""
    problems = load_problems()
    problem = problems[problem_idx]

    code = problem.reference["python"]
    all_tests = problem.visible_tests + problem.hidden_tests

    # Execute the reference solution and test each case
    namespace: dict[str, object] = {}
    exec(code, namespace)

    entrypoint = namespace[problem.entrypoint]
    assert callable(entrypoint)
    for test in all_tests:
        case: CaseSpec = test
        result = entrypoint(*case.args)
        assert result == case.expected, (
            f"Problem {problem.id}, test {case.name}: expected {case.expected}, got {result}"
        )


@pytest.mark.parametrize("problem_idx", range(20))
def test_javascript_reference_passes(problem_idx: int, tmp_path: Path) -> None:
    """JavaScript reference solution must pass all tests when node is available."""
    # Check if node is available
    try:
        subprocess.run(["node", "--version"], capture_output=True, check=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        pytest.skip("node not available")

    problems = load_problems()
    problem = problems[problem_idx]

    code = problem.reference["javascript"]
    all_tests = problem.visible_tests + problem.hidden_tests

    # Build a test harness that evaluates each case
    test_cases_json = json.dumps(
        [{"name": t.name, "args": t.args, "expected": t.expected} for t in all_tests]
    )

    harness = f"""
{code}

const testCases = {test_cases_json};
const results = [];

for (const test of testCases) {{
  try {{
    const result = {problem.entrypoint}(...test.args);
    const passed = JSON.stringify(result) === JSON.stringify(test.expected);
    results.push({{name: test.name, passed, result}});
  }} catch (err) {{
    results.push({{name: test.name, passed: false, error: err.message}});
  }}
}}

console.log(JSON.stringify(results));
"""

    with tempfile.NamedTemporaryFile(mode="w", dir=tmp_path, suffix=".js") as f:
        f.write(harness)
        f.flush()

        proc = subprocess.run(
            ["node", f.name],
            capture_output=True,
            text=True,
            timeout=10,
        )

        if proc.returncode != 0:
            pytest.fail(f"Node execution failed for {problem.id}:\n{proc.stderr}")

        results = json.loads(proc.stdout)
        for res in results:
            assert res["passed"], (
                f"Problem {problem.id}, test {res['name']}: "
                f"failed with result {res.get('result')} or error {res.get('error')}"
            )


def test_problem_entrypoint_valid() -> None:
    """Every problem must have an entrypoint that matches the pattern."""
    import re

    pattern = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
    problems = load_problems()
    for problem in problems:
        assert pattern.match(problem.entrypoint), (
            f"Problem {problem.id} has invalid entrypoint: {problem.entrypoint}"
        )


def test_problem_signatures_complete() -> None:
    """Every problem must have signatures for both languages."""
    problems = load_problems()
    for problem in problems:
        assert "python" in problem.signatures, f"Problem {problem.id} missing Python signature"
        assert "javascript" in problem.signatures, (
            f"Problem {problem.id} missing JavaScript signature"
        )


def test_problem_has_enough_hidden_tests() -> None:
    """Every problem must have at least 5 hidden tests (contract requirement)."""
    problems = load_problems()
    for problem in problems:
        assert len(problem.hidden_tests) >= 5, (
            f"Problem {problem.id} has only {len(problem.hidden_tests)} hidden tests, "
            f"needs at least 5"
        )
