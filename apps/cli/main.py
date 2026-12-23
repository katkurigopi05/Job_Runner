"""Reads the command line, runs one command, and turns the outcome into an exit code."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
import uuid
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

from pydantic import ValidationError

from apps.cli import crawl, export, machine, matches, review, setup, tailoring
from apps.cli.output import CommandError, ExitCode, Result
from apps.mcp.client import ApiCallFailed, ApiDidNotAnswer, ApiUnavailable
from packages.core.config import SettingsEnvFileError

Command = Callable[[argparse.Namespace], Awaitable[Result]]

SAMPLE_ID = "0b0f4a52-6d0e-4c1c-9a53-3f8f6f0c2a11"
MAX_SHORTLIST = 200
EXIT_CODES = "exit codes: 0 done, 1 failed, 2 wrong use, 3 API not running, 4 waiting for the owner"


def _instruction(text: str) -> str:
    asked = text.strip()
    if not 0 < len(asked) <= tailoring.MAX_INSTRUCTION:
        raise argparse.ArgumentTypeError(
            f"the instruction must be 1 to {tailoring.MAX_INSTRUCTION} characters"
        )
    return asked


def _limit(text: str) -> int:
    if not text.isdecimal() or not 1 <= int(text) <= MAX_SHORTLIST:
        raise argparse.ArgumentTypeError(f"must be a number from 1 to {MAX_SHORTLIST}")
    return int(text)


def _posting_id(text: str) -> uuid.UUID:
    try:
        return uuid.UUID(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a posting id; `jobrunner shortlist` prints them"
        ) from None


def _application_id(text: str) -> uuid.UUID:
    try:
        return uuid.UUID(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not an application id") from None


def _resume_id(text: str) -> uuid.UUID:
    try:
        return uuid.UUID(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a résumé id") from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jobrunner",
        description="Check, preview and plan from a terminal. Nothing here approves, submits, "
        "starts a crawl or saves a résumé in Job Runner.",
        epilog=EXIT_CODES,
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def add(name: str, run_it: Command, about: str, example: str = "") -> argparse.ArgumentParser:
        command = commands.add_parser(
            name,
            help=about,
            description=about,
            epilog=f"example:\n  jobrunner {name} {example}".rstrip() + f"\n\n{EXIT_CODES}",
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        command.add_argument("--json", action="store_true", help="print JSON and nothing else")
        command.set_defaults(run_it=run_it)
        return command

    def for_posting(command: argparse.ArgumentParser) -> None:
        command.add_argument("posting", type=_posting_id, metavar="POSTING", help="a posting's id")
        command.add_argument("--profile", help="a profile's label or id, when there are several")

    add("doctor", machine.doctor, "Check this computer's setup. Works with the API down.")
    add("setup", setup.setup, "The first-run steps: which are done, and the next command.")
    settings = add(
        "settings", setup.settings, "The settings you changed, by name. Never a value.", "--check"
    )
    settings.add_argument(
        "--check", action="store_true", help="look for mistakes in the env file instead"
    )
    add("status", crawl.status, "Whether the crawler is working, and how fresh the postings are.")

    discover = add(
        "discover", crawl.discover, "Count what company discovery has left to do.", "--preview"
    )
    discover.add_argument(
        "--preview", action="store_true", required=True, help="required: discovery is only shown"
    )

    shortlist = add(
        "shortlist", matches.shortlist, "Your scored postings, best first.", "--limit 5 --undecided"
    )
    shortlist.add_argument("--limit", type=_limit, default=10, help="how many (default 10)")
    shortlist.add_argument("--profile", help="a profile's label or id")
    shortlist.add_argument("--role", help="one of the feed's role names")
    shortlist.add_argument("--keywords", help="words to look for, separated by commas")
    shortlist.add_argument("--undecided", action="store_true", help="only those not decided yet")

    for_posting(add("explain", matches.explain, "Why a posting is ranked where it is.", SAMPLE_ID))

    plan = add(
        "plan", tailoring.plan, "What your résumé should lead with for a posting.", SAMPLE_ID
    )
    for_posting(plan)
    plan.add_argument("--track", choices=tailoring.TRACKS, default="swe", help="the kind of role")

    propose = add(
        "propose",
        tailoring.propose,
        "Ask a model to reword one résumé line. Nothing is saved.",
        f'{SAMPLE_ID} experience:3 "say the result first"',
    )
    for_posting(propose)
    propose.add_argument("line", metavar="LINE", help="a line's id, as `plan` prints it")
    propose.add_argument("instruction", type=_instruction, help="what to change about the line")
    propose.add_argument(
        "--yes", action="store_true", help="allow a provider that is not on this computer"
    )

    add("review", review.review, "What is waiting for your decision, and where to decide.")

    exported = add(
        "export",
        export.export,
        "Write one application as a new folder, without your private details.",
        f"{SAMPLE_ID} ./acme",
    )
    exported.add_argument(
        "application", nargs="?", type=_application_id, metavar="APPLICATION", help="its id"
    )
    exported.add_argument("dir", nargs="?", type=Path, metavar="DIR", help="a folder to create")
    exported.add_argument(
        "--read", type=Path, metavar="DIR", help="check an export and print its summary instead"
    )
    exported.add_argument(
        "--include-private", action="store_true", help="keep your private details; needs --yes"
    )
    exported.add_argument("--yes", action="store_true", help="agree to write private details")

    rendered = add(
        "render",
        export.render,
        "Save a résumé as a file.",
        f"{SAMPLE_ID} --format pdf --out resume.pdf",
    )
    rendered.add_argument("resume", type=_resume_id, metavar="RESUME", help="a résumé's id")
    rendered.add_argument("--format", choices=export.FORMATS, required=True)
    rendered.add_argument("--out", type=Path, required=True, metavar="FILE")
    rendered.add_argument("--force", action="store_true", help="replace the file if it is there")
    return parser


async def _outcome(args: argparse.Namespace) -> Result:
    """Run the command, with one sentence and one exit code for each way it can fail."""
    try:
        command: Command = args.run_it
        return await command(args)
    except ApiUnavailable as exc:
        raise CommandError(str(exc), ExitCode.NO_API) from exc
    except (ApiDidNotAnswer, ApiCallFailed) as exc:
        raise CommandError(str(exc)) from exc
    except SettingsEnvFileError as exc:
        raise CommandError(str(exc)) from exc
    except ValidationError as exc:
        # The names only: the error itself quotes the values, and .env holds keys.
        names = ", ".join(sorted({str(part) for bad in exc.errors() for part in bad["loc"]}))
        raise CommandError(
            f"These settings are not valid: {names}. `jobrunner settings --check` says what "
            "each one allows."
        ) from None
    except UnicodeDecodeError:
        raise CommandError("The settings file is not UTF-8 text, so it cannot be read.") from None


async def run(argv: Sequence[str] | None = None) -> int:
    try:
        try:
            args = build_parser().parse_args(argv)
        except SystemExit as exc:  # argparse has printed its own help or error
            return int(exc.code or 0)
        # A library that logs to stdout would break the JSON.
        with contextlib.redirect_stdout(sys.stderr):
            result = await _outcome(args)
        print(json.dumps(result.data, indent=2, ensure_ascii=False) if args.json else result.text)
    except CommandError as exc:
        print(f"jobrunner: {exc}", file=sys.stderr)
        return exc.code
    except Exception as exc:
        origin = exc.__traceback__
        while origin is not None and origin.tb_next is not None:
            origin = origin.tb_next
        where = (
            f"{Path(origin.tb_frame.f_code.co_filename).name}:{origin.tb_lineno}"
            if origin is not None
            else "an unknown location"
        )
        # Not the error's own text: it can quote a setting or a résumé.
        print(f"jobrunner: unexpected error, {type(exc).__name__} at {where}.", file=sys.stderr)
        return ExitCode.FAILED
    return result.code


def main() -> int:
    return asyncio.run(run())
