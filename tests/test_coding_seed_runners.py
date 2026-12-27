"""Exercise the problem bank through the submission runners."""

import asyncio
import subprocess
import sys

import pytest

from packages.interview.coding.contracts import Language, Problem, RunnerName, RunnerUnavailable
from packages.interview.coding.problems import load_problems
from packages.interview.coding.runner import IMAGES, get_runner

BANK = load_problems()
SHAPE_EXAMPLES = ("reverse-linked-list", "invert-binary-tree", "min-stack")
# The answer to n = 9 is the longest output any problem in the bank asks a runner to carry.
LONGEST_OUTPUT = "n-queens"
RUNNER_PROBLEMS = list(BANK.values())[:20] + [
    BANK[problem_id] for problem_id in (*SHAPE_EXAMPLES, LONGEST_OUTPUT)
]


@pytest.mark.parametrize("problem", RUNNER_PROBLEMS, ids=lambda problem: problem.id)
@pytest.mark.parametrize("language", ["python", "javascript"])
@pytest.mark.parametrize("runner_name", ["local", "docker"])
def test_reference_submission(
    problem: Problem, language: Language, runner_name: RunnerName
) -> None:
    if runner_name == "local" and sys.platform != "darwin":
        pytest.skip("The local runner requires macOS sandbox-exec.")

    runner = get_runner(runner_name)
    cases = problem.visible_tests + problem.hidden_tests
    try:
        result = asyncio.run(
            runner.run(
                language,
                problem.reference[language],
                entrypoint=problem.entrypoint,
                tests=cases,
            )
        )
    except RunnerUnavailable:
        if runner_name == "docker":
            image = IMAGES[language]
            inspection = subprocess.run(
                ["docker", "image", "inspect", image], capture_output=True, text=True, timeout=3
            )
            if inspection.returncode and "No such image:" in inspection.stderr:
                pytest.skip(f"Docker image is absent: {image}")
        raise

    assert result.exit_code == 0, result.stderr
    assert not result.timed_out
    assert not result.truncated
    assert result.tests is not None
    assert [case.name for case in result.tests] == [case.name for case in cases]
    assert [(case.name, case.message) for case in result.tests if not case.passed] == []
