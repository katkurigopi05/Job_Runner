"""Which jobs a newly loaded model can be trusted with, from its scores alone.

    python -m scripts.model_entry_test --provider kaggle
    python -m scripts.model_entry_test --provider kaggle --save report.json

Asks the model 40 short questions on made-up text, the same ones for every
model. Exits 1 when no job is allowed, and 2 when the test could not start.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

import structlog

from packages.llm.entry_test import EntryReport, ProbeResult, run_entry_test
from packages.llm.provider import LLMError, build_provider


def _line(result: ProbeResult) -> str:
    verdict = "pass" if result.reached else "FAIL"
    errors = f", {result.errors} calls failed" if result.errors else ""
    return (
        f"{verdict}  {result.name} ({result.job}): {result.passed} of {result.total}, "
        f"needs {result.needed}, {result.seconds:.1f}s{errors}"
    )


def render(report: EntryReport) -> str:
    """One line for each probe, then the jobs. Each case's result is in the saved file."""
    jobs = ", ".join(report.allowed_jobs) or "nothing"
    return "\n".join([*map(_line, report.results), f"Can be used for: {jobs}"])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Test which jobs a model can be used for.")
    parser.add_argument("--provider", required=True, help="the provider to test, such as kaggle")
    parser.add_argument("--save", type=Path, metavar="PATH", help="write the full report as JSON")
    args = parser.parse_args(argv)
    # Found out now rather than after 40 calls.
    if args.save and (args.save.is_dir() or not args.save.parent.is_dir()):
        parser.error(f"cannot write to {args.save}")

    try:
        provider = build_provider(args.provider)
    except LLMError as exc:
        print(exc, file=sys.stderr)
        return 2
    report = asyncio.run(run_entry_test(provider))
    print(render(report))
    if args.save:
        args.save.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return 0 if report.allowed_jobs else 1


if __name__ == "__main__":
    # One log line for each call would bury the scores.
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
    raise SystemExit(main())
